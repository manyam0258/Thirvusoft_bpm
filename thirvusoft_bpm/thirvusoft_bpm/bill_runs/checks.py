"""BILL-28: what must be right before a payment request goes to a parent.

`evaluate` looks at rows of a Bill Run and says for each one: Ready, Held (somebody has to correct something) or
Left Out (nothing to send), with the reason. It only reads, so it can run as often as needed.
"""

import re
from collections import defaultdict

import frappe
from frappe import _
from frappe.query_builder.functions import Sum
from frappe.utils import (
	cint,
	flt,
	fmt_money,
	formatdate,
	getdate,
	nowdate,
	round_based_on_smallest_currency_fraction,
	validate_email_address,
)

from thirvusoft_bpm.thirvusoft_bpm.custom.py import full_year
from thirvusoft_bpm.thirvusoft_bpm.custom.py.bill_run import FULL_YEAR, TERM_INSTALLMENTS
from thirvusoft_bpm.thirvusoft_bpm.custom.py.fee_advances import get_balances
from thirvusoft_bpm.thirvusoft_bpm.custom.py.program_enrollment import get_exited_students

RUN = "Bill Run"
ROW = "Bill Run Invoice"

READY = "Ready"
HELD = "Held"
QUEUED = "Queued"
SENT = "Sent"
FAILED = "Failed"
LEFT_OUT = "Left Out"

# Typing errors of the large mail providers. Mails to them reach nobody, or somebody else.
MISTYPED_DOMAINS = frozenset(
	(
		"gamil.com gmai.com gmaiil.com gmail.cm gmail.co gmail.con gmail.om gmaila.com gmaill.com gmal.com "
		"gmali.com gmaul.com gmial.com gmil.com gnail.com hotmai.com hotmail.con hotmail.om hotmaill.com "
		"hotmial.com outllook.com outlok.com outlook.con reddifmail.com redifmail.com yaho.co.in yaho.com "
		"yahoo.con yhaoo.com"
	).split()
)


def get_bill(row):
	"""(doctype, name) of the bill of a row: an invoice, or the Full Year order (BILL-22)."""
	if row.get("sales_order"):
		return "Sales Order", row.sales_order
	return "Sales Invoice", row.sales_invoice


def split_addresses(text):
	"""(usable, wrong) addresses of a text with one or more of them."""
	usable, wrong = [], []
	for part in re.split(r"[,;\s]+", text or ""):
		address = part.strip()
		if not address:
			continue
		domain = address.rpartition("@")[2].lower()
		good = validate_email_address(address) == address and domain not in MISTYPED_DOMAINS
		target = usable if good else wrong
		if address.lower() not in [other.lower() for other in target]:
			target.append(address)
	return usable, wrong


def get_guardian_addresses(students):
	"""{student: text with the addresses the guardians have today}."""
	addresses = defaultdict(list)
	if students:
		guardian, link = frappe.qb.DocType("Guardian"), frappe.qb.DocType("Student Guardian")
		rows = (
			frappe.qb.from_(link)
			.join(guardian)
			.on(guardian.name == link.guardian)
			.select(link.parent, guardian.email_address)
			.where(link.parenttype == "Student")
			.where(link.parent.isin(list(students)))
			.orderby(link.idx)
		).run()
		for student, address in rows:
			if address:
				addresses[student].append(address)
	return {student: ",".join(found) for student, found in addresses.items()}


def get_open_requests(bills, doctype="Sales Invoice"):
	"""{bill: its Payment Requests that are not cancelled}, oldest first."""
	requests = defaultdict(list)
	for request in frappe.get_all(
		"Payment Request",
		filters={
			"reference_doctype": doctype,
			"reference_name": ["in", list(bills)],
			"docstatus": ["<", 2],
		},
		fields=["name", "reference_name", "docstatus", "creation"],
		order_by="creation asc",
	):
		requests[request.reference_name].append(request)
	return requests


def get_gateway_account(company):
	"""The account `build_payment_request` takes: the oldest one of the company."""
	accounts = frappe.get_all(
		"Payment Gateway Account",
		filters={"company": company},
		fields=["name", "payment_account", "message", "non_payment_message"],
		order_by="creation asc",
		limit=1,
	)
	return accounts[0] if accounts else None


def get_run_problems(run):
	"""What stops the whole run, as texts."""
	problems = []
	account = get_gateway_account(run.company)
	if not account:
		problems.append(_("The company has no Payment Gateway Account."))
	else:
		if not account.payment_account:
			problems.append(_("The Payment Gateway Account has no account, so no payment link can be made."))
		if not (run.email_template or account.message):
			problems.append(_("There is no message: choose one, or fill it in the Payment Gateway Account."))
		if not (run.no_payment_template or account.non_payment_message):
			problems.append(_("There is no message for parents who have nothing to pay."))
	if not frappe.db.get_value("Company", run.company, "default_email"):
		problems.append(_("The company has no email address, which gets a copy of each mail."))
	account = {"enable_outgoing": 1, "default_outgoing": 1}
	if not frappe.db.exists("Email Account", account) and not frappe.conf.mail_server:
		problems.append(_("There is no default Email Account for outgoing mails."))
	return problems


def get_net_payable(invoice, with_previous_dues):
	"""The amount to pay as `update_custom_net_payable` keeps it on the invoice, but up to date."""
	amount = flt(invoice.outstanding_amount)
	if with_previous_dues:
		amount += flt(invoice.custom_previous_outstanding_amount)
	return round_based_on_smallest_currency_fraction(amount, invoice.currency, 2)


def get_owed(invoices, company):
	"""{invoice name: what the family has to pay today}, from the General Ledger as on the bill."""
	previous = company.outstanding_receivable_account if company.enable_prevoius_amount else None
	advance = company.default_advance_received_account
	accounts = {invoice.debit_to for invoice in invoices} | {previous, advance}
	balances = get_balances({invoice.customer for invoice in invoices}, accounts)
	offers = [invoice for invoice in invoices if invoice.custom_installment_type == FULL_YEAR]
	installments = get_open_installments(offers, previous)
	owed = {}
	for invoice in invoices:
		if invoice.custom_installment_type == FULL_YEAR:
			# Its own account keeps the offers of all years open. The installments of the year are part of it.
			dues = balances.get((invoice.customer, previous), 0) - installments.get(invoice.name, 0)
			owed[invoice.name] = flt(invoice.outstanding_amount) + dues
			continue
		accounts = {invoice.debit_to, previous}
		owed[invoice.name] = sum(balances.get((invoice.customer, account), 0) for account in accounts)
		if is_installment(invoice) and advance not in accounts:
			# Money that came in after the bill was made and is not matched with it yet.
			owed[invoice.name] += min(balances.get((invoice.customer, advance), 0), 0)
	return owed


def get_open_installments(full_year_bills, account):
	"""{Full Year bill: what is open on `account` from the installments of the same child and year}."""
	if not full_year_bills or not account:
		return {}
	bill, schedule = frappe.qb.DocType("Sales Invoice"), frappe.qb.DocType("Fee Schedule")
	other, other_schedule = bill.as_("other"), schedule.as_("other_schedule")
	return dict(
		(
			frappe.qb.from_(bill)
			.join(schedule)
			.on(schedule.name == bill.fee_schedule)
			.join(other)
			.on(other.customer == bill.customer)
			.join(other_schedule)
			.on(
				(other_schedule.name == other.fee_schedule)
				& (other_schedule.academic_year == schedule.academic_year)
			)
			.select(bill.name, Sum(other.outstanding_amount))
			.where(bill.name.isin([invoice.name for invoice in full_year_bills]))
			.where(other.docstatus == 1)
			.where(other.debit_to == account)
			.where(other.custom_installment_type.isin(TERM_INSTALLMENTS))
			.groupby(bill.name)
		).run()
	)


def load_invoices(names, company):
	"""{name: invoice} with `net`, the amount to ask for, and `owed`, what the family owes on the ledger."""
	invoices = frappe.get_all(
		"Sales Invoice",
		filters={"name": ["in", list(names)]},
		fields=[
			"name",
			"docstatus",
			"is_return",
			"company",
			"currency",
			"customer",
			"debit_to",
			"student",
			"student_name",
			"student_email",
			"program",
			"fee_schedule",
			"due_date",
			"outstanding_amount",
			"custom_installment_type",
			"custom_previous_outstanding_amount",
		],
	)
	owed = get_owed(invoices, company) if invoices else {}
	for invoice in invoices:
		invoice.net = get_net_payable(invoice, company.enable_prevoius_amount)
		# A credit is not a demand: nothing to pay is nothing to pay, whatever the family has too much.
		invoice.owed = max(owed[invoice.name], 0)
		if (
			max(invoice.net, 0) < invoice.owed
			and not company.enable_prevoius_amount
			and not is_installment(invoice)
		):
			invoice.owed = max(invoice.net, 0)  # such a bill leaves previous dues out on purpose
	return {invoice.name: invoice for invoice in invoices}


def load_orders(names, company):
	"""{name: Full Year order}. Its amounts are read from the ledger now, so they cannot be out of date."""
	orders = frappe.get_all(
		"Sales Order",
		filters={"name": ["in", list(names)]},
		fields=[
			"name",
			"docstatus",
			"status",
			"company",
			"currency",
			"customer",
			"student",
			"student_name",
			"program",
			"fee_schedule",
			"delivery_date as due_date",
			"rounded_total",
			"grand_total",
			"custom_installment_type",
			"custom_paid_on",
			"custom_allow_after_installment",
		],
	)
	amounts = full_year.get_amounts(orders, company)
	for order in orders:
		order.is_order = True
		order.net = order.owed = amounts[order.name].net
		installment_paid = amounts[order.name].installment_paid
		order.nothing_left = installment_paid and order.net <= 0
		order.installment_paid = installment_paid and not full_year.is_allowed_after_installment(order)
	return {order.name: order for order in orders}


def mark_students_who_left(bills):
	"""`left` on bills of children whose enrollment for the year and class of the bill was disabled after the bill
	was made. Bills made later leave them out anyway (ENR-01)."""
	schedules = frappe.get_all(
		"Fee Schedule",
		filters={"name": ["in", list({bill.fee_schedule for bill in bills if bill.fee_schedule})]},
		fields=["name", "academic_year", "program"],
	)
	classes = {row.name: (row.academic_year, row.program) for row in schedules}
	by_class = defaultdict(list)
	for bill in bills:
		if bill.student and bill.fee_schedule in classes:
			by_class[classes[bill.fee_schedule]].append(bill)
	for (academic_year, program), found in by_class.items():
		left = get_exited_students([bill.student for bill in found], academic_year, program)
		for bill in found:
			bill.left = bill.student in left


def evaluate(run, rows):
	"""{row name: values}. `rows` need `name`, the bill, `payment_request` and `send_anyway`."""
	names = {"Sales Invoice": set(), "Sales Order": set()}
	for row in rows:
		doctype, name = get_bill(row)
		names[doctype].add(name)
	company = frappe.db.get_value(
		"Company",
		run.company,
		[
			"enable_prevoius_amount",
			"outstanding_receivable_account",
			"default_advance_received_account",
			"razorpay_charges",
		],
		as_dict=True,
	)
	bills = {
		"Sales Invoice": load_invoices(names["Sales Invoice"], company) if names["Sales Invoice"] else {},
		"Sales Order": load_orders(names["Sales Order"], run.company) if names["Sales Order"] else {},
	}
	mark_students_who_left([bill for found in bills.values() for bill in found.values()])
	students = {bill.student for found in bills.values() for bill in found.values() if bill.student}
	addresses = get_guardian_addresses(students)
	requests = {
		doctype: get_open_requests(found, doctype) if found else {} for doctype, found in bills.items()
	}
	charge = flt(company.razorpay_charges) if cint(run.add_gateway_charge) else 0

	result = {}
	for row in rows:
		doctype, name = get_bill(row)
		bill = bills[doctype].get(name)
		if not bill:
			result[row.name] = {"status": LEFT_OUT, "reason": _("The invoice no longer exists.")}
			continue
		net = bill.net
		usable, wrong = split_addresses(addresses.get(bill.student) or bill.get("student_email"))
		others = [r for r in requests[doctype].get(name, ()) if r.name != row.payment_request]
		status, reason = get_verdict(run, bill, usable, wrong, others, cint(row.send_anyway))
		result[row.name] = {
			"status": status,
			"reason": reason,
			"note": _("Not sent to {0}: the address is wrong.").format(", ".join(wrong))
			if wrong and usable
			else None,
			"student": bill.student,
			"student_name": bill.student_name,
			"program": bill.program,
			"company": bill.company,
			"email_to": ", ".join(usable),
			"amount": net + net * charge / 100 if net > 0 else net,
		}
	return result


def is_installment(invoice):
	return invoice.custom_installment_type in TERM_INSTALLMENTS


def get_reason_to_leave_out(bill):
	"""There is nothing to send for this bill any more."""
	if bill.get("is_order"):
		if bill.docstatus == 2:
			return _("The order is cancelled.")
		if bill.custom_paid_on:
			return _("The Full Year is paid.")
		if bill.status == "Closed":
			return _("The order is closed.")
		if bill.nothing_left:
			return _("Installment I is paid, and nothing is left to pay for the Full Year.")
	elif bill.docstatus == 2:
		return _("The invoice is cancelled.")
	elif bill.is_return:
		return _("It is a credit note.")


def get_verdict(run, bill, usable, wrong, requests, send_anyway):
	"""(status, reason) of one bill."""
	if reason := get_reason_to_leave_out(bill):
		return LEFT_OUT, reason
	submitted = [request for request in requests if request.docstatus == 1]
	if submitted:
		return LEFT_OUT, _("Already requested with {0} on {1}.").format(
			submitted[-1].name, formatdate(submitted[-1].creation)
		)

	reasons = []
	if bill.docstatus == 0:
		reasons.append(
			_("The order is a draft: submit it.")
			if bill.get("is_order")
			else _("The invoice is a draft: submit it.")
		)
	if bill.company != run.company or (bill.custom_installment_type or "") != (run.installment_type or ""):
		reasons.append(_("The invoice belongs to another company or installment type."))
	if requests:
		reasons.append(_("There is a draft request {0}: submit or delete it.").format(requests[-1].name))
	if not usable:
		reasons.append(
			_("The parent's email address is wrong: {0}. Correct it in Guardian.").format(", ".join(wrong))
			if wrong
			else _("No parent has an email address. Add it in Guardian.")
		)
	if not send_anyway:
		reasons += get_reasons_to_look(bill)
	valid_until = run.expiry_date or bill.due_date
	if bill.net > 0 and valid_until and getdate(valid_until) < getdate(nowdate()):
		reasons.append(
			_("The payment link would have ended on {0}: set Link Valid Until in the run.").format(
				formatdate(valid_until)
			)
		)
	return (HELD, " ".join(reasons)) if reasons else (READY, None)


def get_reasons_to_look(bill):
	"""What staff can overrule with Send Anyway."""
	if bill.get("installment_paid"):
		return [
			_(
				"Installment I is paid, so the Full Year is not offered any more: leave it out, or use Send "
				"Anyway to make an exception."
			)
		]
	reasons = []
	if bill.get("left"):
		reasons.append(
			_(
				"The child has left, the enrollment is disabled: cancel the bill, or use Send Anyway if the family "
				"still has to pay it."
			)
		)
	asked = max(bill.net, 0)
	if abs(asked - max(bill.owed, 0)) <= 1:
		return reasons
	return [
		*reasons,
		_("The request would ask for {0}, but the family owes {1} on the ledger.").format(
			fmt_money(asked, currency=bill.currency), fmt_money(bill.owed, currency=bill.currency)
		),
		_("Match their payments in Payment Reconciliation, or use Send Anyway.")
		if asked > bill.owed
		else _(
			"Previous dues or a later booking are missing on the bill. Cancel it and make it again from its Fee "
			"Schedule, or use Send Anyway: the rest then comes on the next bill."
		),
	]

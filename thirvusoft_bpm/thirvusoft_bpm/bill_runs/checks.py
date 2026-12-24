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


def get_open_requests(invoices):
	"""{invoice: its Payment Requests that are not cancelled}, oldest first."""
	requests = defaultdict(list)
	for request in frappe.get_all(
		"Payment Request",
		filters={
			"reference_doctype": "Sales Invoice",
			"reference_name": ["in", list(invoices)],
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


def get_balances(invoices, previous_account=None):
	"""{invoice name: what the family owes in all, on the account of the invoice and on the one of previous dues}."""
	if not invoices:
		return {}
	accounts = {invoice.debit_to for invoice in invoices} | {previous_account} - {None, ""}
	entry = frappe.qb.DocType("Payment Ledger Entry")
	rows = (
		frappe.qb.from_(entry)
		.select(entry.party, entry.account, Sum(entry.amount))
		.where(entry.delinked == 0)
		.where(entry.party_type == "Customer")
		.where(entry.party.isin(list({invoice.customer for invoice in invoices})))
		.where(entry.account.isin(list(accounts)))
		.groupby(entry.party, entry.account)
	).run()
	amounts = {(customer, account): flt(amount) for customer, account, amount in rows}
	return {
		invoice.name: sum(
			amounts.get((invoice.customer, account), 0) for account in {invoice.debit_to, previous_account}
		)
		for invoice in invoices
	}


def evaluate(run, rows):
	"""{row name: values}. `rows` need `name`, `sales_invoice`, `payment_request` and `send_anyway`."""
	names = {row.sales_invoice for row in rows}
	invoices = {
		invoice.name: invoice
		for invoice in frappe.get_all(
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
				"due_date",
				"outstanding_amount",
				"custom_installment_type",
				"custom_previous_outstanding_amount",
			],
		)
	}
	addresses = get_guardian_addresses({i.student for i in invoices.values() if i.student})
	requests = get_open_requests(names)
	company = frappe.db.get_value(
		"Company",
		run.company,
		["enable_prevoius_amount", "outstanding_receivable_account", "razorpay_charges"],
		as_dict=True,
	)
	balances = get_balances(
		list(invoices.values()),
		company.outstanding_receivable_account if company.enable_prevoius_amount else None,
	)
	charge = flt(company.razorpay_charges) if cint(run.add_gateway_charge) else 0

	result = {}
	for row in rows:
		invoice = invoices.get(row.sales_invoice)
		if not invoice:
			result[row.name] = {"status": LEFT_OUT, "reason": _("The invoice no longer exists.")}
			continue
		net = get_net_payable(invoice, company.enable_prevoius_amount)
		usable, wrong = split_addresses(addresses.get(invoice.student) or invoice.student_email)
		others = [r for r in requests.get(invoice.name, ()) if r.name != row.payment_request]

		# Compared with the amount asked for: a credit can be deducted already, as negative previous dues.
		owed = max(balances[invoice.name], 0)
		too_much = net > 0 and net - owed > 1 and not row.send_anyway

		status, reason = get_verdict(run, invoice, net, usable, wrong, others, owed if too_much else None)
		result[row.name] = {
			"status": status,
			"reason": reason,
			"note": _("Not sent to {0}: the address is wrong.").format(", ".join(wrong))
			if wrong and usable
			else None,
			"student": invoice.student,
			"student_name": invoice.student_name,
			"program": invoice.program,
			"company": invoice.company,
			"email_to": ", ".join(usable),
			"amount": net + net * charge / 100 if net > 0 else net,
		}
	return result


def get_verdict(run, invoice, net, usable, wrong, requests, owed):
	"""(status, reason) of one invoice. `owed` is given if the family owes less than `net`."""
	if invoice.docstatus == 2 or invoice.is_return:
		return LEFT_OUT, _("The invoice is cancelled.") if invoice.docstatus == 2 else _("It is a credit note.")
	submitted = [request for request in requests if request.docstatus == 1]
	if submitted:
		return LEFT_OUT, _("Already requested with {0} on {1}.").format(
			submitted[-1].name, formatdate(submitted[-1].creation)
		)

	reasons = []
	if invoice.docstatus == 0:
		reasons.append(_("The invoice is a draft: submit it."))
	if invoice.company != run.company or (invoice.custom_installment_type or "") != (
		run.installment_type or ""
	):
		reasons.append(_("The invoice belongs to another company or installment type."))
	if requests:
		reasons.append(_("There is a draft request {0}: submit or delete it.").format(requests[-1].name))
	if not usable:
		reasons.append(
			_("The parent's email address is wrong: {0}. Correct it in Guardian.").format(", ".join(wrong))
			if wrong
			else _("No parent has an email address. Add it in Guardian.")
		)
	if owed is not None:
		reasons.append(
			_(
				"The request would ask for {0}, but the family owes {1} on the ledger. Match their payments in "
				"Payment Reconciliation, or use Send Anyway."
			).format(fmt_money(net, currency=invoice.currency), fmt_money(owed, currency=invoice.currency))
		)
	valid_until = run.expiry_date or invoice.due_date
	if net > 0 and valid_until and getdate(valid_until) < getdate(nowdate()):
		reasons.append(
			_("The payment link would have ended on {0}: set Link Valid Until in the run.").format(
				formatdate(valid_until)
			)
		)
	return (HELD, " ".join(reasons)) if reasons else (READY, None)

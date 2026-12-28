"""BILL-29: advances and previous dues on the installment bills.

Rule (user, 2026-12-25): a balance on the Outstanding Receivable Account of the Company, dues or credit, comes
onto the bill as Previous Outstanding Amount. Advances come only from the Default Advance Received Account,
whichever account the Company has there at the moment the bill is saved.

ERPNext's tick box "Allocate Advances Automatically (FIFO)" takes from both accounts, so a credit was deducted
twice. On Installment I to III staff see and use the same tick box, but the rows are filled here. A Full Year
invoice is an offer and never takes an advance. All other invoices keep ERPNext's behaviour.
"""

import frappe
from erpnext.controllers.accounts_controller import (
	get_advance_journal_entries,
	get_advance_payment_entries_for_regional,
)
from frappe import _
from frappe.query_builder.functions import Sum
from frappe.utils import cint, flt, get_link_to_form, getdate

from thirvusoft_bpm.thirvusoft_bpm.custom.py.bill_run import FULL_YEAR, TERM_INSTALLMENTS


def is_installment_bill(doc):
	return doc.get("custom_installment_type") in TERM_INSTALLMENTS and not cint(doc.get("is_return"))


def get_advance_account(company):
	return frappe.db.get_value("Company", company, "default_advance_received_account")


def get_balances(customers, accounts):
	"""{(customer, account): balance} from the General Ledger, like the previous dues on the bills.

	The Payment Ledger is not used: it lacks the payments of some older invoices (OQ-43).
	"""
	accounts = set(accounts) - {None, ""}
	if not customers or not accounts:
		return {}
	entry = frappe.qb.DocType("GL Entry")
	rows = (
		frappe.qb.from_(entry)
		.select(entry.party, entry.account, Sum(entry.debit - entry.credit))
		.where(entry.is_cancelled == 0)
		.where(entry.party_type == "Customer")
		.where(entry.party.isin(list(customers)))
		.where(entry.account.isin(list(accounts)))
		.groupby(entry.party, entry.account)
	).run()
	return {(customer, account): flt(amount) for customer, account, amount in rows}


# ---------------------------------------------------------------- Company settings


def get_setup_problems(company, installment_type):
	"""Settings of the Company without which the bills would miss previous dues or advances, as texts."""
	if installment_type not in (*TERM_INSTALLMENTS, FULL_YEAR):
		return []
	settings = frappe.db.get_value(
		"Company",
		company,
		[
			"enable_prevoius_amount",
			"outstanding_receivable_account",
			"book_advance_payments_in_separate_party_account",
			"default_advance_received_account",
			"custom_full_year_discount",
			"default_discount_account",
		],
		as_dict=True,
	)
	problems = []
	if not settings.enable_prevoius_amount:
		problems.append(_("<b>Enable Previous Amount</b> is off: switch it on."))
	if not settings.outstanding_receivable_account:
		problems.append(_("<b>Outstanding Receivable Account</b> is empty: choose the account."))
	if not settings.book_advance_payments_in_separate_party_account:
		problems.append(_("<b>Book Advance Payments in Separate Party Account</b> is off: switch it on."))
	if not settings.default_advance_received_account:
		problems.append(_("<b>Default Advance Received Account</b> is empty: choose the account."))
	if installment_type == FULL_YEAR and flt(settings.custom_full_year_discount):
		if not settings.default_discount_account:
			problems.append(
				_(
					"<b>Default Payment Discount Account</b> is empty: choose the account for the Full Year "
					"discount on the receipts."
				)
			)
	return problems


def stop_on_setup_problems(company, installment_type):
	problems = get_setup_problems(company, installment_type)
	if problems:
		frappe.throw(
			_("Nothing was created. First correct this in Company {0}, then try again:").format(
				get_link_to_form("Company", company)
			)
			+ "<ul>"
			+ "".join(f"<li>{problem}</li>" for problem in problems)
			+ "</ul>",
			title=_("Company Settings"),
		)


# ---------------------------------------------------------------- Sales Invoice


def before_validate(doc, method=None):
	"""doc_events: Sales Invoice.before_validate. Keeps ERPNext from filling the advances of fee bills."""
	if doc.get("custom_installment_type") == FULL_YEAR and not cint(doc.get("is_return")):
		doc.allocate_advances_automatically = 0
		doc.set("advances", [])
	elif is_installment_bill(doc) and cint(doc.allocate_advances_automatically):
		doc.allocate_advances_automatically = 0
		doc.flags.fee_advances = True


def take_advances(doc):
	"""Part of Sales Invoice.validate, after ERPNext's own checks and the concessions."""
	if doc.flags.fee_advances:
		doc.flags.fee_advances = None
		doc.allocate_advances_automatically = 1
		account = get_advance_account(doc.company)
		fill_advances(doc, [account] if account else [])
	elif doc.flags.advance_accounts:
		fill_advances(doc, doc.flags.advance_accounts)
	elif is_installment_bill(doc) and doc.advances:
		stop_on_rows_of_previous_dues(doc)


def stop_on_rows_of_previous_dues(doc):
	"""With the tick box off, ERPNext's button "Get Advances Received" still takes from both accounts."""
	settings = frappe.db.get_value(
		"Company", doc.company, ["enable_prevoius_amount", "outstanding_receivable_account"], as_dict=True
	)
	previous = settings.outstanding_receivable_account
	if not settings.enable_prevoius_amount or not previous:
		return
	wrong = [str(row.idx) for row in doc.advances if get_source_account(row) == previous]
	if wrong:
		frappe.throw(
			_(
				"Advances, rows {0}: this money is on {1}, whose balance is on the bill already as Previous "
				"Outstanding Amount. Delete these rows, or tick Allocate Advances Automatically."
			).format(", ".join(wrong), frappe.bold(previous)),
			title=_("Deducted twice"),
		)


def get_source_account(row):
	if row.reference_type == "Payment Entry":
		return frappe.db.get_value("Payment Entry", row.reference_name, "paid_from")
	return frappe.db.get_value("Journal Entry Account", row.reference_row, "account")


def fill_advances(doc, accounts):
	entries = get_advance_entries(doc, accounts)
	if not entries and not doc.advances:
		return

	doc.calculate_taxes_and_totals()  # a concession changes the amount after ERPNext's calculation
	doc.set("advances", [])
	left = flt(doc.base_rounded_total) or flt(doc.base_grand_total)
	# Money that was moved away with a journal entry still counts as unused on the receipt, until somebody matches
	# the two. The ledger knows better: never take more than it has (BILL-29).
	balance = sum(get_balances({doc.customer}, accounts).values())
	left = min(left, max(-balance, 0))
	for entry in entries:
		amount = flt(min(left, flt(entry.amount)), doc.precision("total_advance"))
		if amount <= 0:
			break
		doc.append(
			"advances",
			{
				"reference_type": entry.reference_type,
				"reference_name": entry.reference_name,
				"reference_row": entry.reference_row,
				"remarks": entry.remarks,
				"advance_amount": flt(entry.amount),
				"allocated_amount": amount,
				"ref_exchange_rate": flt(entry.exchange_rate),
				"difference_posting_date": doc.posting_date,
				"account": entry.get("paid_from"),
			},
		)
		left -= amount
	doc.calculate_taxes_and_totals()
	doc.set_payment_schedule()


def get_advance_entries(doc, accounts):
	"""Unused payments and journal entries of the family on `accounts`, the oldest first."""
	if not accounts or not doc.customer:
		return []
	orders = get_full_year_orders(doc)
	unallocated = not cint(doc.get("only_include_allocated_payments"))
	payments = get_advance_payment_entries_for_regional(
		"Customer", doc.customer, accounts, "Sales Order", orders, None, unallocated
	)
	journals = get_advance_journal_entries(
		"Customer",
		doc.customer,
		accounts,
		"credit_in_account_currency",
		"Sales Order",
		orders,
		unallocated,
	)
	payments = leave_out_locked_receipts(payments)
	return [entry for entry in [*payments, *journals] if flt(entry.amount) > 0]


def leave_out_locked_receipts(payments):
	"""Without the receipts that ERPNext v15 cannot match with a new bill, because of the lock date of the
	accounts ("Accounts Frozen Till Date").

	To add a match, v15 takes back the earlier ones of the receipt and books them again. If they are before the
	lock date it refuses, and then the whole bill could not be submitted, for whatever small rest. The money stays
	on the advance account; the Bill Run holds the bill if it asks for more than the family owes.
	"""
	lock_date = get_lock_date()
	names = {payment.reference_name for payment in payments}
	if not lock_date or not names:
		return payments
	matched = {}
	for row in frappe.get_all(
		"Payment Entry Reference",
		filters={
			"parent": ["in", list(names)],
			"reference_doctype": ["in", ["Sales Invoice", "Journal Entry", "Payment Entry"]],
		},
		fields=["parent", "reconcile_effect_on", "reference_doctype", "reference_name"],
		order_by="parent, idx",
	):
		matched.setdefault(row.parent, row)  # ERPNext looks at the date of the first one

	received = dict(
		frappe.get_all("Payment Entry", {"name": ["in", list(names)]}, ["name", "posting_date"], as_list=True)
	)

	def is_locked(payment):
		posting_date = received[payment.reference_name]
		if payment.reference_row:  # money on a Full Year order: the whole receipt is booked again
			return getdate(posting_date) <= lock_date
		if row := matched.get(payment.reference_name):
			day = row.reconcile_effect_on or max(
				getdate(posting_date),
				getdate(frappe.db.get_value(row.reference_doctype, row.reference_name, "posting_date")),
			)
			return getdate(day) <= lock_date
		return False

	locked = {payment.reference_name for payment in payments if is_locked(payment)}
	return [payment for payment in payments if payment.reference_name not in locked]


def get_lock_date():
	"""The day until which this user cannot change bookings, as ERPNext v15 checks it. v16 has the date in the
	Company and only adds the new match, so nothing has to be left out there."""
	if not frappe.get_meta("Accounts Settings").has_field("acc_frozen_upto"):
		return None
	lock_date, role = (
		frappe.db.get_single_value("Accounts Settings", field)
		for field in ("acc_frozen_upto", "frozen_accounts_modifier")
	)
	if not lock_date or (role in frappe.get_roles() and frappe.session.user != "Administrator"):
		return None
	return getdate(lock_date)


def get_full_year_orders(doc):
	"""Full Year orders of the child for the same year (BILL-22): ERPNext offers money that was paid on an
	order only to invoices made from that order, but the installments are invoices of their own."""
	if not is_installment_bill(doc) or not doc.get("fee_schedule"):
		return []
	schedule = frappe.qb.DocType("Fee Schedule")
	order = frappe.qb.DocType("Sales Order")
	year = frappe.db.get_value("Fee Schedule", doc.fee_schedule, "academic_year")
	rows = (
		frappe.qb.from_(order)
		.join(schedule)
		.on(schedule.name == order.fee_schedule)
		.select(order.name)
		.where(order.docstatus == 1)
		.where(order.customer == doc.customer)
		.where(order.company == doc.company)
		.where(schedule.custom_installment_type == FULL_YEAR)
		.where(schedule.academic_year == year)
	).run()
	return [name for (name,) in rows]


# ---------------------------------------------------------------- Set Advance


def set_advance(invoices, accounts):
	"""Take the advances of draft invoices from the chosen accounts, now.

	With the Company's advance account on an installment the tick box is set, so a later receipt still counts
	when the bill is submitted. With any other account the box is cleared: the rows stay as chosen here.
	"""
	result = {"with_advance": 0, "amount": 0, "without": 0, "skipped": []}
	for name in invoices:
		doc = frappe.get_doc("Sales Invoice", name)
		doc.check_permission("write")
		reason = get_reason_to_skip(doc)
		if not reason:
			check_accounts(doc.company, accounts)
			reason = save_with_advances(doc, accounts)
		if reason:
			result["skipped"].append({"invoice": name, "reason": reason})
		elif doc.advances:
			result["with_advance"] += 1
			result["amount"] += flt(doc.total_advance)
		else:
			result["without"] += 1
	return result


def get_reason_to_skip(doc):
	if doc.docstatus != 0:
		return _("Not a draft.")
	if cint(doc.is_return):
		return _("A credit note.")
	if doc.custom_installment_type == FULL_YEAR:
		return _("Full Year is an offer and takes no advance.")


def check_accounts(company, accounts):
	if not accounts:
		frappe.throw(_("Choose the account with the advances."))
	previous = frappe.db.get_value("Company", company, "outstanding_receivable_account")
	for account in accounts:
		if frappe.db.get_value("Account", account, "company") != company:
			frappe.throw(_("Account {0} does not belong to {1}.").format(account, company))
		if account == previous:
			frappe.throw(
				_(
					"{0} cannot be used: its balance is on the bill already, as Previous Outstanding Amount."
				).format(frappe.bold(account)),
				title=_("Set Advance"),
			)


def save_with_advances(doc, accounts):
	"""The reason if the invoice could not be saved."""
	automatic = is_installment_bill(doc) and list(accounts) == [get_advance_account(doc.company)]
	doc.allocate_advances_automatically = cint(automatic)
	doc.flags.advance_accounts = None if automatic else accounts
	frappe.db.savepoint("set_advance")
	try:
		doc.save()
	except frappe.ValidationError as error:
		frappe.db.rollback(save_point="set_advance")
		frappe.clear_last_message()
		return str(error)

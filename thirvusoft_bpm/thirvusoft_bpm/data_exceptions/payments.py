"""Payment checks: money that is not matched with invoices, unpaid invoices without a payment link, and
receipts left in draft."""

from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import add_days, flt, formatdate, getdate, nowdate

from thirvusoft_bpm.thirvusoft_bpm.data_exceptions.bills import (
	get_cancelled_by_credit_note,
	get_student_invoices,
)
from thirvusoft_bpm.thirvusoft_bpm.data_exceptions.common import (
	get_edu_branches,
	get_fee_accounts,
	get_open_credit_notes,
	get_unmatched_credit,
	get_years_to_check,
)
from thirvusoft_bpm.thirvusoft_bpm.data_exceptions.registry import check, row

AREA = "Payments"
ROLES = ("Accounts User", "Accounts Manager")
ONLINE_MODE = "Gateway"  # the mode this app gives to automatic online receipts (custom/py/sales_invoice.py)


@check(
	"P1",
	title="Money received but not matched",
	area=AREA,
	severity="High",
	roles=ROLES,
	description="The student has an open invoice and also money on the ledger that is not matched to any "
	"invoice, so the invoice looks unpaid.",
	how_to_fix="Open Payment Reconciliation, select the company and the student's customer, and match the "
	"money with the invoice.",
)
def money_not_matched(days):
	credit = get_unmatched_credit()
	if not credit:
		return []
	invoices = frappe.get_all(
		"Sales Invoice",
		filters={
			"docstatus": 1,
			"is_return": 0,
			"outstanding_amount": [">", 1],
			"student": ["is", "set"],
			"debit_to": ["in", list({account for _customer, account in credit})],
		},
		fields=["name", "student", "customer", "company", "debit_to", "outstanding_amount", "posting_date"],
		order_by="posting_date asc, name asc",
	)
	cancelled = get_cancelled_by_credit_note([invoice.name for invoice in invoices])
	credit_notes = get_open_credit_notes()
	groups = defaultdict(list)
	for invoice in invoices:
		if invoice.name not in cancelled and (invoice.customer, invoice.debit_to) in credit:
			groups[(invoice.student, invoice.debit_to)].append(invoice)

	branches = get_edu_branches({student for student, _account in groups})
	rows = []
	for (student, account), open_invoices in sorted(groups.items()):
		due = sum(flt(invoice.outstanding_amount) for invoice in open_invoices)
		customers = sorted({invoice.customer for invoice in open_invoices})
		# Credit notes and money counted here are gone for the next student of the same customer.
		for customer in customers:
			used = min(credit_notes.get((customer, account), 0), due)
			if used:
				credit_notes[(customer, account)] -= used
				due -= used
		matchable = 0
		for customer in customers:
			used = min(credit[(customer, account)], due - matchable)
			credit[(customer, account)] -= used
			matchable += used
		matchable = flt(matchable, 2)
		if matchable >= 100:
			rows.append(
				row(
					"Student",
					student,
					(
						_("Money is on the ledger, but {0} open invoice is not matched with it.")
						if len(open_invoices) == 1
						else _("Money is on the ledger, but {0} open invoices are not matched with it.")
					).format(len(open_invoices)),
					part=account,
					student=student,
					edu_branch=branches.get(student),
					company=open_invoices[0].company,
					amount=matchable,
					since=open_invoices[0].posting_date,
				)
			)
	return rows


def get_uncovered_invoices():
	"""Unpaid fee invoices of the years checked, with `academic_year`, that the family's credit (money not
	matched and open credit notes) does not cover. The credit is used once, oldest invoice first: a family
	that has paid needs the money matched (P1), not a payment link."""
	accounts = get_fee_accounts()
	unpaid = {}
	for year in get_years_to_check("P2"):
		for invoice in get_student_invoices(year):
			if (
				invoice.docstatus == 1
				and not invoice.is_return
				and invoice.debit_to == accounts.get(invoice.company)
				and flt(invoice.outstanding_amount) > 1
			):
				invoice.academic_year = year
				unpaid[invoice.name] = invoice
	cancelled = get_cancelled_by_credit_note(list(unpaid))

	credit = defaultdict(float, get_open_credit_notes())
	for key, amount in get_unmatched_credit().items():
		credit[key] += flt(amount)
	uncovered = []
	for invoice in sorted(unpaid.values(), key=lambda i: (i.posting_date, i.name)):
		if invoice.name in cancelled:
			continue
		key, due = (invoice.customer, invoice.debit_to), flt(invoice.outstanding_amount)
		if flt(credit[key], 2) >= due:
			credit[key] -= due
		else:
			uncovered.append(invoice)
	return uncovered


@check(
	"P2",
	title="Unpaid invoice without a payment link",
	area=AREA,
	severity="Medium",
	roles=ROLES,
	description="An unpaid fee invoice of this year without a payment request.",
	how_to_fix="Create the Payment Request from the invoice.",
	days=2,
)
def unpaid_without_payment_link(days):
	latest = getdate(add_days(nowdate(), -days))
	rows = [
		invoice
		for invoice in get_uncovered_invoices()
		if getdate(invoice.posting_date) <= latest and getdate(invoice.creation) <= latest
	]
	if not rows:
		return []
	requested = set(
		frappe.get_all(
			"Payment Request",
			filters={
				"docstatus": 1,
				"reference_doctype": "Sales Invoice",
				"reference_name": ["in", [invoice.name for invoice in rows]],
			},
			pluck="reference_name",
		)
	)
	branches = get_edu_branches({invoice.student for invoice in rows})
	return [
		row(
			"Sales Invoice",
			invoice.name,
			_("No payment request was made for this invoice."),
			student=invoice.student,
			edu_branch=branches.get(invoice.student),
			company=invoice.company,
			amount=invoice.outstanding_amount,
			since=invoice.posting_date,
			academic_year=invoice.academic_year,
		)
		for invoice in rows
		if invoice.name not in requested
	]


@check(
	"P3",
	title="Draft receipt not finished",
	area=AREA,
	severity="High",
	roles=ROLES,
	description="A receipt that is still a draft after the waiting days, so the money is not in the books.",
	how_to_fix="Compare it with the bank, then submit or delete it.",
	days=7,
)
def draft_receipt(days):
	receipts = frappe.get_all(
		"Payment Entry",
		filters={
			"docstatus": 0,
			"payment_type": "Receive",
			"party_type": "Customer",
			"creation": ["<", add_days(nowdate(), 1 - days)],
		},
		fields=["name", "party", "company", "paid_amount", "mode_of_payment", "creation"],
		order_by="name asc",
	)
	if not receipts:
		return []
	students = {}
	for student in frappe.get_all(
		"Student",
		filters={"customer": ["in", list({receipt.party for receipt in receipts})]},
		fields=["name", "customer", "edu_branch"],
		order_by="name asc",
	):
		students.setdefault(student.customer, student)

	rows = []
	for receipt in receipts:
		made = getdate(receipt.creation)
		if receipt.mode_of_payment == ONLINE_MODE:
			problem = _("Paid online on {0}, but the receipt is still a draft.").format(formatdate(made))
		elif receipt.mode_of_payment:
			problem = _("Draft receipt since {0}, paid by {1}.").format(
				formatdate(made), receipt.mode_of_payment
			)
		else:
			problem = _("Draft receipt since {0}.").format(formatdate(made))
		student = students.get(receipt.party, frappe._dict())
		rows.append(
			row(
				"Payment Entry",
				receipt.name,
				problem,
				student=student.name,
				edu_branch=student.edu_branch,
				company=receipt.company,
				amount=receipt.paid_amount,
				since=made,
			)
		)
	return rows

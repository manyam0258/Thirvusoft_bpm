"""Which student invoices count as bills, and which installments are billed for a class. A "term bill" is a
tuition invoice on the fee account. It belongs to one of the three installments; one typed Full Year there
is a term bill with the wrong type, which B5 reports."""

from collections import Counter, defaultdict

import frappe
from frappe.utils import getdate

from thirvusoft_bpm.thirvusoft_bpm.custom.py.bill_run import FULL_YEAR  # noqa: F401  (for the checks)
from thirvusoft_bpm.thirvusoft_bpm.custom.py.bill_run import TERM_INSTALLMENTS as TERMS
from thirvusoft_bpm.thirvusoft_bpm.data_exceptions.common import (
	get_academic_years,
	get_fee_accounts,
	get_manual_invoice_year,
)


def get_student_invoices(year):
	"""Draft and submitted student invoices of the year, returns included. The year of an invoice is that of
	its Fee Schedule; of a manual one see get_manual_invoice_year."""
	start, end = frappe.db.get_value("Academic Year", year, ["year_start_date", "year_end_date"])
	invoices = frappe.db.sql(
		"""
		select si.name, si.student, si.customer, si.company, si.docstatus, si.is_return, si.posting_date,
			si.creation, si.custom_installment_type, si.grand_total, si.outstanding_amount, si.debit_to,
			si.fee_schedule, fs.program, fs.fee_structure,
			fs.custom_installment_type as schedule_installment_type, pe.academic_year as enrollment_year
		from `tabSales Invoice` si
		left join `tabFee Schedule` fs on fs.name = si.fee_schedule
		left join `tabProgram Enrollment` pe on pe.name = si.program_enrollment
		where si.docstatus < 2 and ifnull(si.student, '') != ''
			and (fs.academic_year = %(year)s
				or (ifnull(si.fee_schedule, '') = '' and si.posting_date between %(start)s and %(end)s))
		order by si.posting_date, si.creation, si.name
		""",
		{"year": year, "start": start, "end": end},
		as_dict=True,
	)
	years = get_academic_years()
	return [
		invoice
		for invoice in invoices
		if invoice.fee_schedule
		or get_manual_invoice_year(invoice.posting_date, invoice.enrollment_year, years) == year
	]


def get_full_year_orders(year, docstatus=(0, 1)):
	"""Full Year Sales Orders of the year (BILL-22), oldest first, with the names an invoice has."""
	order, schedule = frappe.qb.DocType("Sales Order"), frappe.qb.DocType("Fee Schedule")
	orders = (
		frappe.qb.from_(order)
		.join(schedule)
		.on(schedule.name == order.fee_schedule)
		.select(
			order.name,
			order.student,
			order.company,
			order.docstatus,
			order.creation,
			order.transaction_date.as_("posting_date"),
			order.custom_installment_type,
			order.grand_total,
		)
		.where(order.docstatus.isin(docstatus))
		.where(order.custom_installment_type == FULL_YEAR)
		.where(schedule.academic_year == year)
		.orderby(order.transaction_date, order.creation, order.name)
	).run(as_dict=True)
	for found in orders:
		found.doctype = "Sales Order"
	return orders


def get_cancelled_by_credit_note(names):
	"""The invoices of `names` that submitted credit notes take back (at least 99%). A smaller credit note
	is a correction."""
	if not names:
		return set()
	rows = frappe.db.sql(
		"""
		select si.name
		from `tabSales Invoice` si
		join `tabSales Invoice` cn on cn.return_against = si.name and cn.is_return = 1 and cn.docstatus = 1
		where si.name in %(names)s and si.grand_total > 0
		group by si.name, si.grand_total
		having sum(abs(cn.grand_total)) >= 0.99 * si.grand_total
		""",
		{"names": tuple(names)},
	)
	return {name for (name,) in rows}


def get_tuition_items():
	"""The items that make an invoice a school fee bill: the largest component of every submitted term Fee
	Structure, also without its class suffix (manual invoices use plain "Tuition")."""
	rows = frappe.db.sql(
		"""
		select c.parent, c.item, c.fees_category
		from `tabFee Component` c
		join `tabFee Structure` s on s.name = c.parent
		where c.parenttype = 'Fee Structure' and s.docstatus = 1 and s.custom_installment in %(terms)s
		order by c.parent, c.amount desc, c.idx
		""",
		{"terms": TERMS},
		as_dict=True,
	)
	largest = {}
	for row in rows:
		largest.setdefault(row.parent, row.item or row.fees_category)
	items = set(filter(None, largest.values()))
	return items | {item.rsplit(" - ", 1)[0] for item in items}


def get_term_bills(year, invoices=None):
	"""{student: [invoice]}: the term bills of the year, drafts included. `invoices`: those of
	get_student_invoices(year), when the caller has them already."""
	accounts = get_fee_accounts()
	candidates = [
		invoice
		for invoice in (get_student_invoices(year) if invoices is None else invoices)
		if not invoice.is_return and invoice.debit_to == accounts.get(invoice.company)
	]
	items = get_tuition_items()
	if not candidates or not items:
		return {}
	names = [invoice.name for invoice in candidates]
	tuition = set(
		frappe.get_all(
			"Sales Invoice Item",
			filters={
				"parenttype": "Sales Invoice",
				"parent": ["in", names],
				"item_code": ["in", list(items)],
			},
			pluck="parent",
		)
	)
	cancelled = get_cancelled_by_credit_note(tuition)

	bills = defaultdict(list)
	for invoice in candidates:
		if invoice.name in tuition and invoice.name not in cancelled:
			bills[invoice.student].append(invoice)
	return dict(bills)


def most_common(values):
	"""The most frequent value; of equally frequent ones the smallest, so that every run says the same."""
	count = Counter(values)
	return min(count, key=lambda value: (-count[value], value))


def get_term_runs(year, enrollments, bills=None):
	"""{(edu_branch, program): {installment: {date, company}}}: the installments billed for a class. One
	counts as billed when at least half of the students who had joined by the run date have a submitted bill
	of that type from a Fee Schedule: a class that grows later stays billed."""
	if bills is None:
		bills = get_term_bills(year)
	classes = defaultdict(dict)  # class: {student: day the student joined it}
	for enrollment in enrollments:
		students = classes[(enrollment.edu_branch, enrollment.program)]
		joined = enrollment.joined
		students[enrollment.student] = min(joined, students.get(enrollment.student, joined))

	runs = defaultdict(dict)
	for key, students in classes.items():
		for installment in TERMS:
			billed = [
				bill
				for student in students
				for bill in bills.get(student, [])
				if bill.docstatus == 1 and bill.fee_schedule and bill.custom_installment_type == installment
			]
			if not billed:
				continue
			date = most_common(getdate(bill.posting_date) for bill in billed)
			joined = {student for student, day in students.items() if day <= date}
			billed_then = joined & {bill.student for bill in billed}
			if not billed_then or len(billed_then) * 2 < len(joined):
				continue
			company = most_common(bill.company for bill in billed if getdate(bill.posting_date) == date)
			runs[key][installment] = frappe._dict(date=date, company=company)
	return dict(runs)

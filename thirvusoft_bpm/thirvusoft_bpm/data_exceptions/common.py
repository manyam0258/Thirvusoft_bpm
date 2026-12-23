"""Queries the checks share: academic years, enrollments, band groups, students who are leaving and money
(bills.py has the invoices). A "band group" is a Student Group of one transport band; the bill run bills
its students."""

import re
from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import getdate, nowdate

from thirvusoft_bpm.thirvusoft_bpm.custom.py.student_group import BANDS, TRANSPORT

# Band groups made before Transport groups carry the band in their name: ...-TB2, ...-TB2-1.
BAND_IN_NAME = re.compile(rf"-TB([{''.join(BANDS)}])(?:-\d+)?$")


def get_current_year():
	"""The latest Academic Year that has started: Education Settings' current year is not kept up to date.
	Fails when there is none, so that a check does not close its rows for want of a year."""
	year = frappe.db.get_value(
		"Academic Year",
		{"year_start_date": ["<=", nowdate()]},
		"name",
		order_by="year_start_date desc",
	)
	if not year:
		frappe.throw(_("No Academic Year has started. Set the start and end dates of the Academic Years."))
	return year


def get_years_to_check(code):
	"""The current year, and every year that still has Open or Accepted rows of the check: the rows of a
	finished year must not be closed just because the year ended."""
	with_rows = frappe.get_all(
		"Data Exception",
		filters={"exception_check": code, "status": ["in", ["Open", "Accepted"]]},
		pluck="academic_year",
		distinct=True,
	)
	names = list(filter(None, with_rows))
	years = frappe.get_all("Academic Year", filters={"name": ["in", names]}, pluck="name")
	return sorted({get_current_year(), *years})


def get_academic_years():
	"""Academic Years that have their days, oldest first."""
	return frappe.get_all(
		"Academic Year",
		filters={"year_start_date": ["is", "set"], "year_end_date": ["is", "set"]},
		fields=["name", "year_start_date", "year_end_date"],
		order_by="year_start_date asc, name asc",
	)


def get_manual_invoice_year(posting_date, enrollment_year, years):
	"""The year of an invoice made without a Fee Schedule, from get_academic_years(). The posting date
	decides. Its program enrollment is the student's newest one at the time it was made, so it only settles
	the days that two years share (they overlap in March); without it those belong to the earlier year."""
	if not posting_date:
		return None
	day = getdate(posting_date)
	found = [year.name for year in years if year.year_start_date <= day <= year.year_end_date]
	if enrollment_year in found:
		return enrollment_year
	return found[0] if found else None


# ------------------------------------------------------------------ enrollments and groups


def get_enrollments(year):
	"""Submitted, not disabled enrollments of enabled students, oldest first. `made` is the day the record
	was made (`created` with the time); `joined` the day the student joined, the earlier of `made` and the
	enrollment date."""
	rows = frappe.db.sql(
		"""
		select pe.name, pe.student, pe.program, pe.trip_band, pe.enrollment_date, pe.creation,
			s.edu_branch, pe.route_no, pe.pickup_location, pe.drop_route, pe.drop_location
		from `tabProgram Enrollment` pe
		join `tabStudent` s on s.name = pe.student
		where pe.docstatus = 1 and pe.custom_disabled = 0 and pe.academic_year = %s and s.enabled = 1
		order by pe.creation, pe.name
		""",
		year,
		as_dict=True,
	)
	for row in rows:
		row.created = row.pop("creation")
		row.made = getdate(row.created)
		enrolled = row.pop("enrollment_date")
		row.joined = min(getdate(enrolled), row.made) if enrolled else row.made
	return rows


def get_band_group_records(year):
	"""The enabled Student Groups of the year that have a transport band, with it as `band`."""
	groups = frappe.get_all(
		"Student Group",
		filters={"academic_year": year, "disabled": 0},
		fields=["name", "group_based_on", "custom_transport_band", "custom_edu_branch", "program"],
	)
	for group in groups:
		if group.group_based_on == TRANSPORT:
			group.band = group.custom_transport_band
		else:
			match = BAND_IN_NAME.search(group.name)
			group.band = match and match.group(1)
	return [group for group in groups if group.band]


def get_band_groups(year):
	"""{group: band} of the year's band groups."""
	return {group.name: group.band for group in get_band_group_records(year)}


def get_band_members(year):
	"""{student: {group: band}} of the active members of the year's band groups."""
	bands = get_band_groups(year)
	members = defaultdict(dict)
	if bands:
		for row in frappe.get_all(
			"Student Group Student",
			filters={"parenttype": "Student Group", "parent": ["in", list(bands)], "active": 1},
			fields=["parent", "student"],
		):
			members[row.student][row.parent] = bands[row.parent]
	return dict(members)


def get_edu_branches(students):
	"""{student: edu_branch}."""
	if not students:
		return {}
	rows = frappe.get_all(
		"Student", filters={"name": ["in", list(students)]}, fields=["name", "edu_branch"]
	)
	return {student.name: student.edu_branch for student in rows}


# ------------------------------------------------------------------ students who leave


def get_transfer_requests(**filters):
	"""Transfer Certificate Requests that are not cancelled, oldest first, with `student`, `made` (day the
	record was made) and `date` (request date, else `made`)."""
	fields = [
		"name",
		"admission_no as student",
		"docstatus",
		"tcr_status",
		"transfer_certificate_request_date",
		"expected_date_of_leaving",
		"creation",
	]
	# The field comes with the approval workflow, not with the DocType.
	if frappe.db.has_column("Transfer Certificate Request", "workflow_state"):
		fields.append("workflow_state")
	requests = frappe.get_all(
		"Transfer Certificate Request",
		filters={"docstatus": ["<", 2], **filters},
		fields=fields,
		order_by="creation asc, name asc",
	)
	for request in requests:
		request.made = getdate(request.creation)
		request.date = request.transfer_certificate_request_date or request.made
	return requests


def get_leaving_students(enrollments):
	"""{student: request}: the latest Transfer Certificate Request made since the student's enrollment whose
	leaving date is not in the future. An older request does not count: the student came back."""
	enrolled = {}
	for enrollment in enrollments:
		student = enrollment.student
		enrolled[student] = max(enrollment.created, enrolled.get(student, enrollment.created))
	if not enrolled:
		return {}

	today = getdate(nowdate())
	return {
		request.student: request
		for request in get_transfer_requests(admission_no=["in", list(enrolled)])
		if request.creation >= enrolled[request.student]
		and (not request.expected_date_of_leaving or request.expected_date_of_leaving <= today)
	}


# ------------------------------------------------------------------ money


def get_fee_accounts():
	"""{company: the receivable account of its fees}."""
	fields = ["name", "custom_fees_account", "default_receivable_account"]
	companies = frappe.get_all("Company", fields=fields)
	accounts = {row.name: row.custom_fees_account or row.default_receivable_account for row in companies}
	return {company: account for company, account in accounts.items() if account}


def get_unmatched_credit():
	"""{(customer, account): amount} of money received on the fee accounts that is not matched to a Sales
	Invoice."""
	accounts = tuple(set(get_fee_accounts().values()))
	if not accounts:
		return {}
	rows = frappe.db.sql(
		"""
		select party, account, -sum(amount)
		from `tabPayment Ledger Entry`
		where delinked = 0 and party_type = 'Customer' and against_voucher_type != 'Sales Invoice'
			and account in %(accounts)s
		group by party, account
		having -sum(amount) > 1
		""",
		{"accounts": accounts},
	)
	return {(customer, account): amount for customer, account, amount in rows}


def get_open_credit_notes():
	"""{(customer, account): amount} of submitted credit notes on the fee accounts that are still open:
	ERPNext books a credit note against itself and leaves the invoice in full. What takes back a fully
	cancelled invoice (the checks leave that one out) is used up by it and does not count."""
	# bills.py imports this module.
	from thirvusoft_bpm.thirvusoft_bpm.data_exceptions.bills import get_cancelled_by_credit_note

	accounts = tuple(set(get_fee_accounts().values()))
	if not accounts:
		return {}
	notes = frappe.db.sql(
		"""
		select cn.customer, cn.debit_to as account, -cn.outstanding_amount as amount, cn.return_against,
			si.outstanding_amount as invoice_due
		from `tabSales Invoice` cn
		left join `tabSales Invoice` si on si.name = cn.return_against
		where cn.docstatus = 1 and cn.is_return = 1 and cn.outstanding_amount < 0
			and cn.debit_to in %(accounts)s
		order by cn.name
		""",
		{"accounts": accounts},
		as_dict=True,
	)
	cancelled = get_cancelled_by_credit_note([note.return_against for note in notes if note.return_against])
	to_take_back = {
		note.return_against: max(note.invoice_due, 0) for note in notes if note.return_against in cancelled
	}
	credit = defaultdict(float)
	for note in notes:
		used = min(note.amount, to_take_back.get(note.return_against, 0))
		if used:
			to_take_back[note.return_against] -= used
		if note.amount > used:
			credit[(note.customer, note.account)] += float(note.amount - used)
	return dict(credit)

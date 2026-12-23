"""Queries the checks share: the academic year, enrollments, band groups, students who are leaving, and
money. A "band group" is a Student Group of one transport band; the bill run bills its students."""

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
	companies = frappe.get_all("Company", fields=["name", "custom_fees_account", "default_receivable_account"])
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

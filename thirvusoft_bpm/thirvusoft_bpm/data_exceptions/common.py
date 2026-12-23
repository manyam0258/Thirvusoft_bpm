"""Queries the checks share: academic years, enrollments, band groups, students who are leaving, student
invoices and money. A "band group" is a Student Group of one transport band; the bill run bills its
students. A "term bill" is a tuition invoice of one of the three installments on the fee account."""

import re
from collections import Counter, defaultdict

import frappe
from frappe import _
from frappe.utils import add_days, getdate, nowdate

from thirvusoft_bpm.thirvusoft_bpm.custom.py.bill_run import FULL_YEAR  # noqa: F401  (for the checks)
from thirvusoft_bpm.thirvusoft_bpm.custom.py.bill_run import TERM_INSTALLMENTS as TERMS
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
	years = frappe.get_all("Academic Year", filters={"name": ["in", list(filter(None, with_rows))]}, pluck="name")
	return sorted({get_current_year(), *years})


def get_year_window(year):
	"""(start, end) of the days that count as this year. Years overlap by some days: those belong to the
	year that started earlier."""
	start, end = frappe.db.get_value("Academic Year", year, ["year_start_date", "year_end_date"])
	earlier = frappe.get_all(
		"Academic Year", filters={"year_start_date": ["<", start]}, pluck="year_end_date"
	)
	if earlier := list(filter(None, earlier)):
		start = max(start, getdate(add_days(max(earlier), 1)))
	return start, end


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


# ------------------------------------------------------------------ student invoices


def get_student_invoices(year):
	"""Draft and submitted student invoices of the year, returns included: those of the year's Fee
	Schedules, and manual ones posted inside the year's days."""
	start, end = get_year_window(year)
	return frappe.db.sql(
		"""
		select si.name, si.student, si.customer, si.company, si.docstatus, si.is_return, si.posting_date,
			si.creation, si.custom_installment_type, si.grand_total, si.outstanding_amount, si.debit_to,
			si.fee_schedule, fs.program, fs.fee_structure,
			fs.custom_installment_type as schedule_installment_type
		from `tabSales Invoice` si
		left join `tabFee Schedule` fs on fs.name = si.fee_schedule
		where si.docstatus < 2 and ifnull(si.student, '') != ''
			and (fs.academic_year = %(year)s
				or (ifnull(si.fee_schedule, '') = '' and si.posting_date between %(start)s and %(end)s))
		order by si.posting_date, si.creation, si.name
		""",
		{"year": year, "start": start, "end": end},
		as_dict=True,
	)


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
			filters={"parenttype": "Sales Invoice", "parent": ["in", names], "item_code": ["in", list(items)]},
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
	counts as billed when at least half of its enrolled students have a submitted bill of that type from a
	Fee Schedule."""
	if bills is None:
		bills = get_term_bills(year)
	classes = defaultdict(set)
	for enrollment in enrollments:
		classes[(enrollment.edu_branch, enrollment.program)].add(enrollment.student)

	runs = defaultdict(dict)
	for key, students in classes.items():
		for installment in TERMS:
			billed = [
				bill
				for student in students
				for bill in bills.get(student, [])
				if bill.docstatus == 1 and bill.fee_schedule and bill.custom_installment_type == installment
			]
			if not billed or len({bill.student for bill in billed}) * 2 < len(students):
				continue
			date = most_common(getdate(bill.posting_date) for bill in billed)
			company = most_common(bill.company for bill in billed if getdate(bill.posting_date) == date)
			runs[key][installment] = frappe._dict(date=date, company=company)
	return dict(runs)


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

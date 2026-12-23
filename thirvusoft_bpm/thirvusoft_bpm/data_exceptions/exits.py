"""Transfer Certificate checks: requests that wait, and students who left with fees still due."""

from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import add_days, flt, formatdate, getdate, nowdate

from thirvusoft_bpm.thirvusoft_bpm.data_exceptions.common import (
	get_fee_accounts,
	get_transfer_requests,
	get_unmatched_credit,
)
from thirvusoft_bpm.thirvusoft_bpm.data_exceptions.registry import check, row

AREA = "Transfer Certificate"


def get_students(names):
	"""{student: {edu_branch, customer}}."""
	rows = frappe.get_all(
		"Student", filters={"name": ["in", list(names)]}, fields=["name", "edu_branch", "customer"]
	)
	return {student.name: student for student in rows}


def get_enrolled_on(names):
	"""{student: time the latest submitted, enabled enrollment was made}. One made after a Transfer
	Certificate Request means the student is back."""
	rows = frappe.get_all(
		"Program Enrollment",
		filters={"student": ["in", list(names)], "docstatus": 1, "custom_disabled": 0},
		fields=["student", "creation"],
		order_by="creation asc",
	)
	return {enrollment.student: enrollment.creation for enrollment in rows}


def request_row(request, problem, students, **kwargs):
	"""No academic year: requests and dues span years."""
	return row(
		"Transfer Certificate Request",
		request.name,
		problem,
		student=request.student,
		edu_branch=students.get(request.student, {}).get("edu_branch"),
		since=request.date,
		**kwargs,
	)


@check(
	"T1",
	title="Transfer Certificate request waiting",
	area=AREA,
	severity="Medium",
	roles=("Academics User", "Education Manager"),
	description="A Transfer Certificate request that is not finished after the waiting days.",
	how_to_fix="Approve the next step, or cancel the request if the student stays.",
	days=30,
)
def request_waiting(days):
	latest_date = getdate(add_days(nowdate(), -days))
	waiting = [
		request
		for request in get_transfer_requests(docstatus=0)
		if request.tcr_status != "Closed" and request.date <= latest_date
	]
	names = {request.student for request in waiting}
	students, enrolled_on = get_students(names), get_enrolled_on(names)

	rows = []
	for request in waiting:
		problem = _("{0} since the request of {1}.").format(
			_(request.get("workflow_state") or "Draft"), formatdate(request.date)
		)
		enrolled = enrolled_on.get(request.student)
		if enrolled and enrolled > request.creation:
			problem += " " + _("The student enrolled again on {0}: cancel this request.").format(
				formatdate(enrolled)
			)
		rows.append(request_row(request, problem, students))
	return rows


@check(
	"T2",
	title="Left with fees still due",
	area=AREA,
	severity="High",
	roles=("Accounts User", "Accounts Manager"),
	description="The certificate is issued or the request is closed, but fees are still due after counting all "
	"money received.",
	how_to_fix="Collect the dues, or clear them with a credit note.",
)
def left_with_dues(days):
	# The latest finished request of each student.
	finished = {
		request.student: request
		for request in get_transfer_requests()
		if request.student and (request.docstatus == 1 or request.tcr_status == "Closed")
	}
	enrolled_on = get_enrolled_on(finished)
	left = {
		student: request
		for student, request in finished.items()
		if not (student in enrolled_on and enrolled_on[student] > request.creation)
	}
	if not left:
		return []

	students = get_students(left)
	credit = get_unmatched_credit()
	rows = []
	for (student, company), (account, due, customers) in sorted(get_outstanding(left).items()):
		customers.add(students.get(student, {}).get("customer"))
		for customer in sorted(filter(None, customers)):
			# Money used here is gone for the next row of the same customer.
			used = min(credit.get((customer, account), 0), max(due, 0))
			if used:
				credit[(customer, account)] -= used
				due -= used
		due = flt(due, 2)
		if due > 1:
			rows.append(
				request_row(
					left[student],
					_("Left, but fees are still due."),
					students,
					key=f"{student}|{company}",  # a later request must not undo an acceptance
					part=company,
					company=company,
					amount=due,
				)
			)
	return rows


def get_outstanding(names):
	"""{(student, company): [fee account, outstanding of all submitted invoices on it, their customers]}."""
	accounts = get_fee_accounts()
	invoices = frappe.get_all(
		"Sales Invoice",
		filters={"docstatus": 1, "student": ["in", list(names)]},
		fields=["student", "customer", "company", "debit_to", "outstanding_amount"],
	)
	totals = defaultdict(lambda: [None, 0, set()])
	for invoice in invoices:
		if invoice.debit_to == accounts.get(invoice.company):
			total = totals[(invoice.student, invoice.company)]
			total[0] = invoice.debit_to
			total[1] += flt(invoice.outstanding_amount)
			total[2].add(invoice.customer)
	return totals

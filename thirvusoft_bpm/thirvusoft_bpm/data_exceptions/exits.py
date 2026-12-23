"""Transfer Certificate checks: requests that wait, and students who left with fees still due."""

from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import add_days, flt, formatdate, getdate, nowdate

from thirvusoft_bpm.thirvusoft_bpm.data_exceptions.common import (
	get_current_year,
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
	"""{student: day the latest submitted, enabled enrollment was made}. One made after a Transfer
	Certificate Request means the student is back."""
	rows = frappe.get_all(
		"Program Enrollment",
		filters={"student": ["in", list(names)], "docstatus": 1, "custom_disabled": 0},
		fields=["student", "creation"],
		order_by="creation asc",
	)
	return {enrollment.student: getdate(enrollment.creation) for enrollment in rows}


def request_row(request, year, problem, students, **kwargs):
	return row(
		"Transfer Certificate Request",
		request.name,
		problem,
		student=request.student,
		edu_branch=students.get(request.student, {}).get("edu_branch"),
		since=request.date,
		academic_year=year,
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
	year = get_current_year()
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
		if enrolled and enrolled > request.made:
			problem += " " + _("The student enrolled again on {0}: cancel this request.").format(
				formatdate(enrolled)
			)
		rows.append(request_row(request, year, problem, students))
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
	year = get_current_year()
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
		if not (student in enrolled_on and enrolled_on[student] > request.made)
	}
	if not left:
		return []

	students = get_students(left)
	credit = get_unmatched_credit()
	rows = []
	for (student, company), (account, due, customers) in get_outstanding(left).items():
		customers.add(students.get(student, {}).get("customer"))
		due = flt(due - sum(credit.get((customer, account), 0) for customer in customers), 2)
		if due > 1:
			problem = _("Left, but fees are still due.")
			rows.append(
				request_row(
					left[student], year, problem, students, part=company, company=company, amount=due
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

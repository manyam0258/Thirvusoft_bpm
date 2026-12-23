"""Admission checks: website registrations that did not become an applicant, and money that stayed on the
applicant's customer after the admission."""

from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import flt

from thirvusoft_bpm.thirvusoft_bpm.data_exceptions.registry import check, row


@check(
	"A1",
	title="Website registration without applicant",
	area="Enrollment",
	severity="High",
	roles=("Academics User", "Education Manager"),
	description="A registration from the website could not become a Student Applicant.",
	how_to_fix="Correct what the registration says. It is tried again every 15 minutes, or with Try Again.",
)
def registrations_without_applicant(days):
	registrations = frappe.get_all(
		"Website Registration",
		filters={"status": "Needs Attention"},
		fields=["name", "message", "edu_branch", "registered_on"],
		order_by="name",
	)
	return [
		row(
			"Website Registration",
			registration.name,
			registration.message,
			edu_branch=registration.edu_branch,
			since=registration.registered_on,
		)
		for registration in registrations
	]


@check(
	"A2",
	title="Money left on the applicant's customer",
	area="Payments",
	severity="High",
	roles=("Accounts User", "Accounts Manager"),
	description="The child is a student, but the customer from the time as an applicant was not renamed to the "
	"admission number. A second customer was used, and the first one still has a balance.",
	how_to_fix="Compare both customers. Then open the applicant's customer, choose Rename, enter the student's "
	"customer and tick Merge with existing.",
)
def money_on_applicant_customer(days):
	students = {
		student.student_applicant: student
		for student in frappe.get_all(
			"Student",
			filters={"student_applicant": ["is", "set"]},
			fields=["name", "student_applicant", "customer", "edu_branch"],
		)
	}
	left = {
		customer.name: students[customer.custom_student_applicant]
		for customer in frappe.get_all(
			"Customer",
			filters={"custom_student_applicant": ["is", "set"]},
			fields=["name", "custom_student_applicant"],
		)
		if customer.custom_student_applicant in students
		and customer.name != students[customer.custom_student_applicant].customer
	}
	if not left:
		return []
	balances = defaultdict(float)
	since = {}
	for entry in frappe.get_all(
		"GL Entry",
		filters={"party_type": "Customer", "party": ["in", list(left)], "is_cancelled": 0},
		fields=["party", "company", "debit", "credit", "posting_date"],
		order_by="posting_date",
	):
		key = (entry.party, entry.company)
		balances[key] += flt(entry.debit) - flt(entry.credit)
		since.setdefault(key, entry.posting_date)
	return [
		row(
			"Customer",
			customer,
			_("Student {0} has the customer {1}, but this one still has a balance.").format(
				left[customer].name, left[customer].customer
			),
			part=company,
			student=left[customer].name,
			edu_branch=left[customer].edu_branch,
			company=company,
			amount=abs(flt(balance, 2)),
			since=since[customer, company],
		)
		for (customer, company), balance in sorted(balances.items())
		if abs(flt(balance, 2)) >= 1
	]

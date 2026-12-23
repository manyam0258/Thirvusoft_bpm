"""Admission checks: website registrations that did not become an applicant."""

import frappe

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

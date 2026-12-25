"""CLN-04: switch off the scripts of the site that are code of this app now.

| Script on the site | Now |
|---|---|
| Payment entry automations | custom/py/online_receipts.py |
| customer creation | website_admissions/applicant.py after_insert |
| Customer Rename | custom/py/student.py use_applicant_customer |
| TCR Financial, TCR Log | doctype Transfer Certificate Request |
| student creation, student | custom/js/student_applicant.js, custom/js/student.js |
| Seat Retain | doctype Transfer Certificate Request, when it is saved |
| program endrollment for seet retain student | custom/py/program_enrollment.py stop_retained_seat |

They are switched off, not deleted, so their text can still be read on the site. Safe to run again.
"""

import frappe

SERVER_SCRIPTS = (
	"Payment entry automations",
	"customer creation",
	"Customer Rename",
	"TCR Financial",
	"TCR Log",
)
CLIENT_SCRIPTS = (
	"student creation",
	"student",
	"Seat Retain",
	"program endrollment for seet retain student",
)


def execute():
	switch_off("Server Script", SERVER_SCRIPTS, "disabled", 1)
	switch_off("Client Script", CLIENT_SCRIPTS, "enabled", 0)
	# The scheduler does not look at the script itself, only at its job
	for job in frappe.get_all(
		"Scheduled Job Type", filters={"server_script": ["in", SERVER_SCRIPTS], "stopped": 0}, pluck="name"
	):
		frappe.get_doc("Scheduled Job Type", job).update({"stopped": 1}).save()


def switch_off(doctype, names, field, off):
	for name in frappe.get_all(doctype, filters={"name": ["in", names], field: 1 - off}, pluck="name"):
		frappe.get_doc(doctype, name).update({field: off}).save()

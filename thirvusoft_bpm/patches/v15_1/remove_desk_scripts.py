"""CLN-04: no scripts on the desk. What they did is code of this app now, so they are removed from the site.

| Script on the site | Now |
|---|---|
| Payment entry automations, PE automation (its older version) | custom/py/online_receipts.py |
| customer creation | website_admissions/applicant.py after_insert |
| Customer Rename, test (a copy of it) | custom/py/student.py use_applicant_customer |
| TCR Financial, TCR Log, Seat Retain, Student info | doctype Transfer Certificate Request |
| student creation, student | custom/js/student_applicant.js, custom/js/student.js |
| program endrollment for seet retain student | custom/py/program_enrollment.py stop_retained_seat |
| Print formats, Discount filter | custom/py/payment_request.py get_fee_print_format |
| razorpay charge | custom/py/payment_request.py |
| payment link | custom/py/razorpay_checkout.py check_expiry_date |
| Payment Entry | ERPNext and Education filter the reference types themselves |
| Fees, Fees-Form, Program Enrollment-Form | nothing: switched off long ago, the last two refused every record |

A script is deleted only if its text is the one that was moved. If somebody has changed it since, it is switched off
and stays, with an entry in the Error Log. Scripts that are not in the list are not touched. Safe to run again.
"""

import hashlib

import frappe

SERVER_SCRIPTS = {
	"customer creation": "75c3a36eb92f78aa",
	"Customer Rename": "a1b4eb53702bcdeb",
	"Discount filter": "0bd9175bf1731378",
	"Payment entry automations": "77bb48366ccf8cb9",
	"payment link": "35a21b683215f7ab",
	"PE automation": "23fb61d917ac113b",
	"Print formats": "037cf6e2fdc57e89",
	"razorpay charge": "537ad18f1b388582",
	"TCR Financial": "e4bc83adc5857358",
	"TCR Log": "b732de50a5f760b7",
	"test": "a1b4eb53702bcdeb",
}
CLIENT_SCRIPTS = {
	"Fees-Form": "f6d3ffcaa00b42f3",
	"Fees": "cb18fcd194c76d82",
	"Payment Entry": "cbfd5f8cae4525f6",
	"program endrollment for seet retain student": "ad89a04c15cb4b83",
	"Program Enrollment-Form": "3bf74f4a06a9ef4e",
	"Seat Retain": "f9dd61e5ac4e5495",
	"student creation": "a03e97bac41a6778",
	"Student info": "c03031c977536c74",
	"student": "d2f13716203ab27d",
}


def execute():
	remove("Server Script", SERVER_SCRIPTS, {"disabled": 1})
	remove("Client Script", CLIENT_SCRIPTS, {"enabled": 0})


def remove(doctype, scripts, off):
	for name in frappe.get_all(doctype, filters={"name": ["in", list(scripts)]}, pluck="name"):
		doc = frappe.get_doc(doctype, name)
		if get_print(doc.script) == scripts[name]:
			stop_jobs(name, delete=True)
			frappe.delete_doc(doctype, name, ignore_permissions=True, force=True)
			continue
		doc.update(off).save(ignore_permissions=True)
		stop_jobs(name)
		frappe.log_error(
			title=f"{doctype} {name}: changed since it was moved into the app",
			message="It is switched off, not deleted. Compare it with the app, then delete it.",
			reference_doctype=doctype,
			reference_name=name,
		)


def stop_jobs(script, delete=False):
	"""The scheduler does not look at the script itself, only at its job."""
	for job in frappe.get_all("Scheduled Job Type", filters={"server_script": script}, pluck="name"):
		if delete:
			frappe.delete_doc("Scheduled Job Type", job, ignore_permissions=True, force=True)
		else:
			frappe.db.set_value("Scheduled Job Type", job, "stopped", 1)


def get_print(script):
	return hashlib.sha256((script or "").encode()).hexdigest()[:16]

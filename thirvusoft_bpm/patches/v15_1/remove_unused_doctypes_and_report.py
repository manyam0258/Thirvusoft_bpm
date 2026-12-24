"""CLN-01: take out doctypes and a report that nothing uses.

- "Multi Advance Table": never had a row or a field that uses it.
- "TS Student Guardian": hidden, incomplete copy of the list "Students" that Education builds on every Guardian.
  Its custom field on Guardian goes with it.
- "Student Balance": report on the retired Fees document, with its button for bulk Payment Requests.

Frappe removes the DocType but keeps its data table, so no row is lost. Safe to run again.
"""

import frappe

DOCTYPES = ("Multi Advance Table", "TS Student Guardian")
REPORT = "Student Balance"


def execute():
	for doctype in DOCTYPES:
		frappe.delete_doc("DocType", doctype, force=True, ignore_missing=True)
	frappe.delete_doc("Report", REPORT, force=True, ignore_missing=True)

"""CLN-02: take out the report "Accounts Receivable for Fees" and what is built on it.

It lists the retired Fees documents; the ledger ("Trial Balance for Party", party type Student) has the real
balances. A saved report and a number card on the dashboard "Accounts" cannot work without it, so they go too.
The dashboard and its other cards stay. Safe to run again.
"""

import frappe

REPORT = "Accounts Receivable for Fees"
SAVED_REPORT = "Account Receivables Student"
CARD = "Account Receivable Fees"


def execute():
	# Only when they still belong to this report: somebody may have made a new one with the same name
	if frappe.db.get_value("Number Card", CARD, "report_name") == REPORT:
		frappe.db.delete("Number Card Link", {"card": CARD})
		frappe.delete_doc("Number Card", CARD, force=True)
	if frappe.db.get_value("Report", SAVED_REPORT, "reference_report") == REPORT:
		frappe.delete_doc("Report", SAVED_REPORT, force=True)
	frappe.delete_doc("Report", REPORT, force=True, ignore_missing=True)

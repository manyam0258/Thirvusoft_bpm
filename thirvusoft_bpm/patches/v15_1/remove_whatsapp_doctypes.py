"""SEC-05: remove the legacy botsender WhatsApp integration.

Deletes the Whatsapp Settings / Whatsapp Log DocTypes and their data, including
copies kept by Frappe's audit tables. Log payloads and settings contained the
provider access token in plain text, so nothing is archived here: take a full
site backup before migrating if the history is needed, and rotate the token.
Idempotent.
"""

import frappe

DOCTYPES = ("Whatsapp Log", "Whatsapp Settings")


def execute():
	for doctype in DOCTYPES:
		if frappe.db.exists("DocType", doctype):
			frappe.delete_doc("DocType", doctype, force=True, ignore_missing=True)

	# delete_doc keeps Single values and does not drop the data table.
	frappe.db.delete("Singles", {"doctype": "Whatsapp Settings"})
	if frappe.db.table_exists("Whatsapp Log"):
		frappe.db.sql_ddl("DROP TABLE `tabWhatsapp Log`")

	# Audit copies that may contain the token.
	for doctype in DOCTYPES:
		frappe.db.delete("Version", {"ref_doctype": doctype})
		frappe.db.delete("Comment", {"reference_doctype": doctype})
		frappe.db.delete("Deleted Document", {"deleted_doctype": doctype})

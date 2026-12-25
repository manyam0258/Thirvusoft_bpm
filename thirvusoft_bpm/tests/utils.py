"""Shared helpers for tests on the empty test site.

Never run tests on a site with production data.
"""

import frappe

# Source fields of `fetch_from`s that this app ships (custom/*.json) but that exist only in the production
# database (2023 GST setup and an old Student field), not in any app. Without them, saving a Sales Invoice
# on an empty site fails with "Unknown column". Definitions copied from production (fkslive-ref, 2026-12-21).
PRODUCTION_ONLY_FETCH_SOURCES = (
	("Address", "gstin", "Data", None),
	("Customer", "export_type", "Select", "\nWith Payment of Tax\nWithout Payment of Tax"),
	(
		"Customer",
		"gst_category",
		"Select",
		"Registered Regular\nRegistered Composition\nUnregistered\nSEZ\nOverseas\nConsumer\nDeemed Export\nUIN Holders",
	),
	("Item", "gst_hsn_code", "Data", None),
	("Item", "is_nil_exempt", "Check", None),
	("Item", "is_non_gst", "Check", None),
	# Core has it from v16 on. The code looks the gateway account of a school up with it.
	("Payment Gateway Account", "company", "Link", "Company"),
	(
		"Student",
		"category",
		"Select",
		"\nGENERAL\nOTHER BACKWARD CLASS\nSCHEDULED CASTE\nSCHEDULED TRIBE",
	),
	("Student", "pen", "Data", None),
	("Student", "student_logs", "Table", "Student Logs"),
	("Student", "virtual_account", "Data", None),
	("Supplier", "gst_transporter_id", "Data", None),
)


def ensure_production_only_fields():
	"""Create the missing fields as production has them. Call first in setUpClass: the DDL commits."""
	for dt, fieldname, fieldtype, options in PRODUCTION_ONLY_FETCH_SOURCES:
		if frappe.get_meta(dt).has_field(fieldname):
			continue
		frappe.get_doc(
			{
				"doctype": "Custom Field",
				"dt": dt,
				"fieldname": fieldname,
				"label": fieldname.replace("_", " ").title(),
				"fieldtype": fieldtype,
				"options": options,
			}
		).insert()

"""ENR-01 / ENR-02: Program Enrollment form layout.

Production orders the form with a "field_order" Property Setter (2025-03-04) that keeps the transport
fields after the Connections tab. Move them to the new Transport tab (before Fees) and put "Disabled" under
Academic Term. Sites without that Property Setter follow the fields' "insert_after"
(custom/program_enrollment.json). Only this list changes; the other Property Setters (naming, list view)
stay. Idempotent.
"""

import json

import frappe

from thirvusoft_bpm.thirvusoft_bpm.custom.py.program_enrollment import TRANSPORT_LAYOUT

DOCTYPE = "Program Enrollment"


def execute():
	name = frappe.db.get_value(
		"Property Setter",
		{"doc_type": DOCTYPE, "doctype_or_field": "DocType", "property": "field_order"},
		"name",
	)
	if not name:
		return

	order = json.loads(frappe.db.get_value("Property Setter", name, "value") or "[]")
	new_order = place_fields(order)
	if new_order != order:
		frappe.db.set_value("Property Setter", name, "value", json.dumps(new_order), update_modified=False)
		frappe.clear_cache(doctype=DOCTYPE)


def place_fields(order):
	"""The field order with "Disabled" after Academic Term and the Transport tab before the Fees tab."""
	moved = {"custom_disabled", *TRANSPORT_LAYOUT}
	order = [fieldname for fieldname in order if fieldname not in moved]

	position = order.index("academic_term") + 1 if "academic_term" in order else len(order)
	order[position:position] = ["custom_disabled"]

	if "fees_tab" in order:
		position = order.index("fees_tab")
	elif "courses" in order:
		position = order.index("courses") + 1
	else:
		position = len(order)
	order[position:position] = list(TRANSPORT_LAYOUT)
	return order

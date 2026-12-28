"""BILL-22: fields and print formats of the Full Year Sales Order. Idempotent."""

from frappe.modules.utils import sync_customizations

from thirvusoft_bpm.thirvusoft_bpm.fee_print_formats import create_order_formats


def execute():
	# Customisations are synced after the patches; the fields have to be there first.
	sync_customizations("thirvusoft_bpm")
	create_order_formats()

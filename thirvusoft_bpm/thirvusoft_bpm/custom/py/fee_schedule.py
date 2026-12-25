import frappe
from education.education.doctype.fee_schedule.fee_schedule import FeeSchedule
from frappe.model.mapper import get_mapped_doc

from thirvusoft_bpm.thirvusoft_bpm.custom.py.fee_advances import stop_on_setup_problems
from thirvusoft_bpm.thirvusoft_bpm.custom.py.student_invoices import stop_if_invoices_exist


class CustomFeeSchedule(FeeSchedule):
	@frappe.whitelist()
	def create_fees(self):
		"""Checks before anything is created or queued: errors of the job show only in the schedule."""
		stop_on_setup_problems(self.company, self.get("custom_installment_type"))
		stop_if_invoices_exist(self)
		super().create_fees()


@frappe.whitelist()
def get_fee_structure(source_name, target_doc=None):
	return get_mapped_doc(
		"Fee Structure",
		source_name,
		{
			"Fee Structure": {"doctype": "Fee Schedule"},
			"Fee Component": {
				"doctype": "Fee Component",
				"field_map": {
					"fees_category": "fees_category",
					"amount": "amount",
					"discount": "discount",
					"total": "total",
				},
			},
		},
		ignore_permissions=True,
	)

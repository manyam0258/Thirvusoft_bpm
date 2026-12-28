# Copyright (c) 2026, BPM and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import getdate

from thirvusoft_bpm.thirvusoft_bpm.bill_runs.checks import ROW


class BillRun(Document):
	"""One sending of payment requests: one company, one installment type, one row per invoice (BILL-28)."""

	def validate(self):
		if not self.is_new() and frappe.db.get_value(self.doctype, self.name, "sending"):
			frappe.throw(_("{0} is sending. Wait until it is through, or stop it first.").format(self.name))
		if self.from_date and self.to_date and getdate(self.from_date) > getdate(self.to_date):
			frappe.throw(_("Posted From is after Posted Until."))

	def on_update(self):
		from thirvusoft_bpm.thirvusoft_bpm.bill_runs.run import check_run

		if self.get_doc_before_save() and (
			self.has_value_changed("expiry_date") or self.has_value_changed("add_gateway_charge")
		):
			check_run(self)

	def on_trash(self):
		if frappe.db.exists(ROW, {"bill_run": self.name, "payment_request": ["is", "set"]}):
			frappe.throw(_("Payment requests were made with this run, so it stays as proof."))
		frappe.db.delete(ROW, {"bill_run": self.name})

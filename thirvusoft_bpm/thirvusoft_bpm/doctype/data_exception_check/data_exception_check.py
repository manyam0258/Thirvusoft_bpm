"""RPT-01: one record per check of the exceptions register; staff set severity, waiting days and who
handles it, or switch it off."""

import frappe
from frappe import _
from frappe.model.document import Document

from thirvusoft_bpm.thirvusoft_bpm.data_exceptions.register import close_rows


class DataExceptionCheck(Document):
	def validate(self):
		if not self.roles:
			frappe.throw(_("Add at least one role under Who sees and handles it."))
		if not self.enabled:
			self.open_count = 0

	def on_update(self):
		before = self.get_doc_before_save()
		if before and before.enabled and not self.enabled:
			close_rows(self.name)

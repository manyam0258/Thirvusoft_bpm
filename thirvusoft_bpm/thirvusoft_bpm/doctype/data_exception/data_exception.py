"""RPT-01: one problem found by a check. The rows are written by data_exceptions/register.py only."""

import frappe
from frappe import _
from frappe.model.document import Document


class DataException(Document):
	def validate(self):
		if not self.flags.from_register:
			frappe.throw(_("Exceptions are kept by the system. Use Accept or Reopen."))

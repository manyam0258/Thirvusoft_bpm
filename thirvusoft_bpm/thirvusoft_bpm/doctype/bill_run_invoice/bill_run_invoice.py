# Copyright (c) 2026, BPM and contributors
# For license information, please see license.txt

from frappe.model.document import Document


class BillRunInvoice(Document):
	"""One invoice of a Bill Run: what was checked, requested and mailed. Written by `bill_runs` only."""

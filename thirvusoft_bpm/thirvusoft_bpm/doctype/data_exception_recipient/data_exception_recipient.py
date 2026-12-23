"""RPT-01: one line of the people who get the morning email: a user and what they want to hear about.

School and Company are for_school and for_company: Frappe fills an empty field named `company` with the user's
default company, and an empty one means all here."""

from frappe.model.document import Document


class DataExceptionRecipient(Document):
	pass

"""RPT-01: who gets the morning email of the exceptions register, and when open rows are repeated."""

import frappe
from frappe import _
from frappe.model.document import Document

from thirvusoft_bpm.thirvusoft_bpm.data_exceptions.register import get_user_checks
from thirvusoft_bpm.thirvusoft_bpm.data_exceptions.setup import update_pages


class DataExceptionSettings(Document):
	def validate(self):
		# Written by the morning run. A form opened before it would bring the old date back, and everything
		# would be new again the next morning.
		self.last_email_on = frappe.db.get_single_value(self.doctype, "last_email_on", cache=False)
		for line in self.recipients:
			user = frappe.db.get_value("User", line.user, ["enabled", "email"], as_dict=True)
			if not user.enabled:
				frappe.throw(_("{0} is disabled. Choose an enabled user.").format(line.user))
			if not user.email:
				frappe.throw(_("{0} has no email address.").format(line.user))
			warn_without_role(line)

	def on_update(self):
		if self.has_value_changed("show_cards"):
			update_pages()


def warn_without_role(line):
	"""Only a warning: the person gets the counts, but cannot open the rows behind them."""
	codes = get_user_checks(line.user)
	if codes is None:  # sees everything
		return
	if codes and line.area != "All":
		codes = frappe.get_all(
			"Data Exception Check", filters={"name": ["in", codes], "area": line.area}, pluck="name"
		)
	if not codes:
		frappe.msgprint(
			_(
				"{0} cannot open these exceptions: none of the user's roles is on the checks of this area."
			).format(line.user)
		)

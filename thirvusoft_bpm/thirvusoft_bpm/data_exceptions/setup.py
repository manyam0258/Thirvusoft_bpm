"""Keep one Data Exception Check record per check in the code, without undoing what staff set on it."""

import frappe

from thirvusoft_bpm.thirvusoft_bpm.data_exceptions import registry


def after_migrate():
	sync_checks()
	save_default_settings()


def save_default_settings():
	"""A Single that was never saved has no defaults in the database. What staff saved stays."""
	if not frappe.db.get_singles_dict("Data Exception Settings"):
		frappe.get_single("Data Exception Settings").save(ignore_permissions=True)


def sync_checks():
	"""Create missing check records; refresh the texts of existing ones (severity, enabled, days and roles
	belong to staff); disable, never delete, those no longer in the code."""
	checks = registry.get_checks()
	fields = ("title", "area", "description", "how_to_fix", "default_days")
	existing = {
		doc.name: doc for doc in frappe.get_all("Data Exception Check", fields=["name", "enabled", *fields])
	}
	for code, check in checks.items():
		values = {
			"title": check.title,
			"area": check.area,
			"description": check.description,
			"how_to_fix": check.how_to_fix,
			"default_days": check.days,
		}
		if code not in existing:
			create_check(check, values)
			continue
		changed = {field: value for field, value in values.items() if existing[code][field] != value}
		if changed:
			frappe.db.set_value("Data Exception Check", code, changed)

	for name, doc in existing.items():
		if name not in checks and doc.enabled:
			switch_off(name)


def switch_off(code):
	"""Without saving the document: its roles may be gone, and after_migrate must not fail on that."""
	# Imported here: register.py imports this module.
	from thirvusoft_bpm.thirvusoft_bpm.data_exceptions.register import close_rows

	frappe.db.set_value("Data Exception Check", code, {"enabled": 0, "open_count": 0})
	close_rows(code)


def create_check(check, values):
	roles = [role for role in dict.fromkeys(check.roles) if frappe.db.exists("Role", role)]
	frappe.get_doc(
		{
			"doctype": "Data Exception Check",
			"code": check.code,
			"severity": check.severity,
			"enabled": 1,
			"days": check.days,
			# A check needs a role; System Manager sees every check anyway.
			"roles": [{"role": role} for role in roles or ["System Manager"]],
			**values,
		}
	).insert(ignore_permissions=True)

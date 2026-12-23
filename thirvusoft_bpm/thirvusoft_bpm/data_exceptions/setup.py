"""What a migration brings in step: one Data Exception Check record per check in the code, without undoing
what staff set on it, the settings, and the cards on the pages staff open every day."""

import json

import frappe
from frappe.utils import cint

from thirvusoft_bpm.thirvusoft_bpm.data_exceptions import registry

SETTINGS = "Data Exception Settings"
# Pages of other apps and the number cards on top of them. ERPNext v16 calls Accounting "Invoicing".
PAGE_CARDS = {
	"Home": ("Enrollment Exceptions", "Billing Exceptions", "Payment Exceptions", "TC Exceptions"),
	"Accounting": ("Billing Exceptions", "Payment Exceptions", "TC Exceptions"),
	"Education": ("Enrollment Exceptions", "TC Exceptions"),
}


def after_migrate():
	sync_checks()
	save_default_settings()
	update_pages()


def save_default_settings():
	"""A Single that was never saved has no defaults in the database. What staff saved stays."""
	if not frappe.db.get_singles_dict(SETTINGS):
		frappe.get_single(SETTINGS).save(ignore_permissions=True)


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


def update_pages():
	"""Put the cards on the pages, or take them off again when staff switched them off in the settings. Runs
	on every migration, because an update of ERPNext can bring its page back without them. A page is never a
	reason to stop a migration."""
	show = cint(frappe.db.get_single_value(SETTINGS, "show_cards", cache=False))
	for page, cards in PAGE_CARDS.items():
		frappe.db.savepoint("data_exception_page")
		try:
			(add_cards if show else remove_cards)(page, cards)
		except Exception:
			frappe.db.rollback(save_point="data_exception_page")
			frappe.log_error(f"Exception cards on the page {page} failed")


def add_cards(page, cards):
	"""On top of the page; a card that staff moved stays where it is."""
	blocks = get_blocks(page)
	if blocks is None:
		return
	labels = get_labels(page)
	cards = [card for card in cards if frappe.db.exists("Number Card", card)]
	for card in cards:
		if card not in labels:
			labels[card] = card
			frappe.get_doc(
				{
					"doctype": "Workspace Number Card",
					"parenttype": "Workspace",
					"parentfield": "number_cards",
					"parent": page,
					"idx": len(labels),
					"number_card_name": card,
					"label": card,
				}
			).db_insert()
	shown = [get_card(block) for block in blocks]
	new = [
		{
			"id": frappe.scrub(card),
			"type": "number_card",
			"data": {"number_card_name": labels[card], "col": 3},
		}
		for card in cards
		if labels[card] not in shown
	]
	save_blocks(page, blocks, new + blocks)


def remove_cards(page, cards):
	blocks = get_blocks(page)
	if blocks is None:
		return
	labels = get_labels(page)
	ours = {labels.get(card, card) for card in cards}
	frappe.db.delete("Workspace Number Card", {"parent": page, "number_card_name": ["in", cards]})
	save_blocks(page, blocks, [block for block in blocks if get_card(block) not in ours])


def get_labels(page):
	"""{card: its label on the page}. A block names the label, which staff can change in the page editor."""
	rows = frappe.get_all(
		"Workspace Number Card",
		filters={"parent": page},
		fields=["number_card_name", "label"],
		order_by="idx",
	)
	return {row.number_card_name: row.label or row.number_card_name for row in rows}


def get_blocks(page):
	"""The blocks of a page, None when the site does not have it."""
	page = frappe.db.get_value("Workspace", page, ["name", "content"], as_dict=True)
	return json.loads(page.content or "[]") if page else None


def get_card(block):
	return block["data"].get("number_card_name") if block["type"] == "number_card" else None


def save_blocks(page, old, new):
	"""Straight to the database. Saving the document would write into the files of the other app in developer
	mode, and a new `modified` would keep the next version of the page of that app from being imported."""
	if new != old:
		frappe.db.set_value("Workspace", page, "content", json.dumps(new), update_modified=False)
	frappe.clear_document_cache("Workspace", page)
	frappe.cache.delete_key("bootinfo")

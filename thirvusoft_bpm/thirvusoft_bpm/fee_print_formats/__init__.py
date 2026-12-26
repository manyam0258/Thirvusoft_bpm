"""The four fee invoice print formats that parents get with a Payment Request (UPG-05).

They were made with Print Designer, which is archived and has no Version 16 release. This is the same page as
one hand-written template (fee_invoice.html and .css) that Frappe 15 and 16 print without that app. The four
formats differ only in the rows below. The font is Frappe's own Inter, cut to Latin letters and the rupee sign
(fonts/, SIL Open Font License); it is stored inside the format, so a PDF needs nothing from outside.
"""

import base64
import hashlib
from pathlib import Path

import frappe

FOLDER = Path(__file__).parent

# "design" is the SHA-256 of the Print Designer body that the template was copied from.
FORMATS = {
	"TermFee": {
		"cash_discount": False,
		"line_discounts": False,
		"advance_field": "total_advance",
		"design": "d09ac8862b4503f44045d93a5bc38211d4877a70a70926afda4ba9b0bc61917b",
	},
	"FY-FEE-PD": {
		"cash_discount": True,
		"line_discounts": False,
		"advance_field": "custom_allocated_amount",
		"design": "3c79c72a1409d7869b69e1f1ad3a526ef0017f022b935093736e2436fec09810",
	},
	"TM-FEE-DISC-PD": {
		"cash_discount": False,
		"line_discounts": True,
		"advance_field": "custom_allocated_amount",
		"design": "db9f827182aa020112bdd12fc66877d35680e7dba566e1bc7e8788cd4b3c341b",
	},
	"DISC-FEE-PD-FY": {
		"cash_discount": True,
		"line_discounts": True,
		"advance_field": "custom_allocated_amount",
		"design": "0c18e0da16c44bed2e5e3ef404e7105800446ebba5982e155c72b40b8a807d70",
	},
}

# BILL-22: the same page for the Full Year order. Made by `create_order_formats`.
ORDER_FORMATS = {
	"Full Year Order": {
		"cash_discount": True,
		"line_discounts": False,
		"advance_field": "custom_allocated_amount",
	},
	"Full Year Order (Concession)": {
		"cash_discount": True,
		"line_discounts": True,
		"advance_field": "custom_allocated_amount",
	},
}

FONT_WEIGHTS = {"Regular": 400, "SemiBold": 600, "Bold": 700}

PRINT_DESIGNER_FIELDS = (
	"print_designer_print_format",
	"print_designer_preview_img",
	"print_designer_after_table",
	"print_designer_settings",
	"print_designer_header",
	"print_designer_footer",
	"print_designer_body",
	"print_designer_template_app",
)


def replace_design(name):
	"""Put the new template into an existing format and keep the old design as "<name> (old)", disabled.

	The name stays, because Payment Requests refer to it. Returns True if the format was changed. A format that
	is missing or already hand-written is left alone, and so is one whose design was edited after it was copied:
	replacing that would silently drop the edit.
	"""
	if not frappe.db.exists("Print Format", name):
		return False

	doc = frappe.get_doc("Print Format", name)
	if doc.custom_format:
		return False

	old_design = doc.get("print_designer_body")
	if old_design:
		if fingerprint(old_design) != FORMATS[name]["design"]:
			report_edited_design(name)
			return False
		keep_old_design(doc)

	doc.update({**get_design(name), "print_designer": 0, **dict.fromkeys(PRINT_DESIGNER_FIELDS)})
	doc.save()
	return True


def get_design(name):
	return {
		"custom_format": 1,
		"print_format_type": "Jinja",
		"html": get_html(name),
		"css": get_css(),
		"margin_top": 0,
		"margin_bottom": 0,
		"margin_left": 0,
		"margin_right": 0,
	}


def create_order_formats():
	"""An existing format is left alone: staff may have changed it."""
	for name in ORDER_FORMATS:
		if not frappe.db.exists("Print Format", name):
			doc = frappe.new_doc("Print Format")
			doc.update({"doc_type": "Sales Order", "module": "Thirvusoft Bpm", "standard": "No"})
			doc.update(get_design(name))
			doc.insert(set_name=name, ignore_permissions=True)
	allow_order_formats()


def allow_order_formats():
	"""A site can limit the print formats of a Payment Request to a fixed list, and refuses all others.

	The first one of the list is the default of a new request, so ours go to the end.
	"""
	filters = {"doc_type": "Payment Request", "field_name": "print_format", "property": "options"}
	for setter in frappe.get_all("Property Setter", filters=filters, fields=["name", "value"]):
		known = (setter.value or "").strip("\n").split("\n")
		missing = [name for name in ORDER_FORMATS if name not in known]
		if missing and any(known):
			end = "\n" if setter.value.endswith("\n") else ""  # an empty choice
			value = "\n".join(known + missing) + end
			frappe.db.set_value("Property Setter", setter.name, "value", value)
	frappe.clear_cache(doctype="Payment Request")


def keep_old_design(doc):
	name = f"{doc.name} (old)"
	if frappe.db.exists("Print Format", name):
		return
	old = frappe.copy_doc(doc)
	old.disabled = 1
	if old.get("print_designer_preview_img"):
		old.print_designer_preview_img = (
			None  # only a thumbnail; copying it logs an error if the file is gone
		)
	old.insert(set_name=name)


def report_edited_design(name):
	message = (
		f"Print Format {name} was edited in Print Designer after its design was copied into the app (UPG-05). "
		"It was not replaced. Add the edit to fee_print_formats/fee_invoice.html, then replace it."
	)
	print(message)
	frappe.log_error(title=f"Print Format {name} not replaced", message=message)


def fingerprint(design):
	return hashlib.sha256(design.encode()).hexdigest()


def get_html(name):
	settings = FORMATS.get(name) or ORDER_FORMATS[name]
	return (
		f"{{%- set show_cash_discount = {int(settings['cash_discount'])} -%}}\n"
		f"{{%- set show_line_discounts = {int(settings['line_discounts'])} -%}}\n"
		f'{{%- set advance_field = "{settings["advance_field"]}" -%}}\n'
	) + (FOLDER / "fee_invoice.html").read_text()


def get_css():
	return (FOLDER / "fee_invoice.css").read_text() + "".join(
		font_face(style, weight) for style, weight in FONT_WEIGHTS.items()
	)


def font_face(style, weight):
	font = base64.b64encode((FOLDER / "fonts" / f"Inter-{style}.ttf").read_bytes()).decode()
	# local() has to come first: Frappe adds "!important" to a property that starts with url(), which breaks
	# the font.
	return (
		f'@font-face {{ font-family: "Fee Inter"; font-weight: {weight}; '
		f'src: local("Fee Inter"), url("data:font/ttf;base64,{font}") format("truetype"); }}\n'
	)

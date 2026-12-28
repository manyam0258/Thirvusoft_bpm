"""UPG-05: the fee print formats without Print Designer."""

import re
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase as FrappeTestCase

from thirvusoft_bpm.patches.v15_1.fee_formats_without_print_designer import execute
from thirvusoft_bpm.thirvusoft_bpm import fee_print_formats
from thirvusoft_bpm.thirvusoft_bpm.fee_print_formats import FORMATS, fingerprint, get_css, get_html

DESIGN = '[{"type": "page", "note": "test design"}]'


class TestFeePrintFormats(FrappeTestCase):
	def setUp(self):
		for name in FORMATS:
			for existing in (name, f"{name} (old)"):
				frappe.delete_doc("Print Format", existing, force=True, ignore_missing=True)

	def tearDown(self):
		frappe.db.rollback()

	def make_format(self, name, design=None, **values):
		doc = frappe.new_doc("Print Format")
		doc.update({"doc_type": "Sales Invoice", "standard": "No", **values})
		if design:
			doc.update({"print_designer": 1, "print_designer_body": design})
		return doc.insert(set_name=name)

	def with_known_design(self):
		"""The test design counts as the one the template was copied from."""
		known = {name: {**settings, "design": fingerprint(DESIGN)} for name, settings in FORMATS.items()}
		return patch.object(fee_print_formats, "FORMATS", known)

	def needs_print_designer(self):
		if not frappe.get_meta("Print Format").has_field("print_designer_body"):
			self.skipTest("Print Designer is not installed")

	def test_patch_replaces_the_design_and_keeps_the_old_one(self):
		self.needs_print_designer()
		for name in FORMATS:
			self.make_format(name, DESIGN)
			thumbnail = f"/private/files/missing-{name}.jpg"
			frappe.db.set_value("Print Format", name, "print_designer_preview_img", thumbnail)

		with self.with_known_design(), patch("frappe.log_error") as log_error:
			execute()

		log_error.assert_not_called()

		for name in FORMATS:
			new = frappe.get_doc("Print Format", name)
			self.assertEqual((new.custom_format, new.print_designer, new.disabled), (1, 0, 0))
			self.assertFalse(new.print_designer_body)
			self.assertEqual((new.html, new.css), (get_html(name), get_css()))
			old = frappe.get_doc("Print Format", f"{name} (old)")
			self.assertEqual((old.custom_format, old.print_designer, old.disabled), (0, 1, 1))
			self.assertEqual(old.print_designer_body, DESIGN)

	def test_second_run_changes_nothing(self):
		self.make_format("TermFee")
		execute()
		frappe.db.set_value("Print Format", "TermFee", "html", "<p>edited by staff</p>")
		frappe.clear_document_cache("Print Format", "TermFee")
		execute()
		self.assertEqual(frappe.db.get_value("Print Format", "TermFee", "html"), "<p>edited by staff</p>")

	def test_design_edited_since_the_copy_is_left_alone(self):
		self.needs_print_designer()
		self.make_format("TermFee", DESIGN)
		with patch.object(fee_print_formats.frappe, "log_error") as log_error:
			execute()
		self.assertEqual(log_error.call_count, 1)
		doc = frappe.get_doc("Print Format", "TermFee")
		self.assertEqual((doc.custom_format, doc.print_designer_body), (0, DESIGN))
		self.assertFalse(frappe.db.exists("Print Format", "TermFee (old)"))

	def test_missing_formats_are_not_created(self):
		execute()
		self.assertFalse(frappe.get_all("Print Format", {"name": ["in", list(FORMATS)]}))

	def test_each_format_prints_its_own_rows(self):
		rows = {
			"TermFee": ["Invoice Total", "Advance Adjusted (Less)", "Past Dues (Add)", "Net Payable"],
			"TM-FEE-DISC-PD": ["Invoice Total", "Advance Adjusted (Less)", "Past Dues (Add)", "Net Payable"],
			"FY-FEE-PD": [
				"Invoice Total",
				"Cash Discount @ 5% (Less)",
				"Advance Adjusted (Less)",
				"Past Dues (Add)",
				"Net Payable",
			],
		}
		rows["DISC-FEE-PD-FY"] = rows["FY-FEE-PD"]
		plain = ["Sl", "Fee Component", "Fee Amount"]
		discount = [*plain, "Discount (%)", "Discount Amount", "Net Amount"]

		for name in FORMATS:
			page = self.render(name)
			self.assertEqual([row[0].removesuffix(" :") for row in page["totals"]], rows[name], name)
			self.assertEqual(page["columns"], discount if "DISC" in name else plain, name)

	def test_amounts_come_from_the_same_fields_as_before(self):
		advance = {name: dict(self.render(name)["totals"])["Advance Adjusted (Less) :"] for name in FORMATS}
		self.assertIn("300.00", advance.pop("TermFee"))  # total_advance
		for name, value in advance.items():
			self.assertIn("400.00", value, name)  # custom_allocated_amount

		page = self.render("DISC-FEE-PD-FY")
		amounts = [re.sub(r"[^\d.]", "", cell) for cell in page["lines"][0][2:]]
		self.assertEqual(amounts, ["1000.00", "10.0", "100.00", "900.00"])
		self.assertIn("900.00", self.render("TermFee")["lines"][0][2])  # rate

	def test_text_is_escaped_and_empty_fields_print_no_label(self):
		html = self.render("TermFee", student_name="A & <b>B</b>")["html"]
		self.assertIn("A &amp; &lt;b&gt;B&lt;/b&gt;", html)
		self.assertNotIn("Installment :", html)

	def test_format_needs_nothing_from_outside(self):
		for name in FORMATS:
			self.assertNotRegex(get_html(name) + get_css(), r"https?://|print_designer")

	def render(self, name, **values):
		invoice = frappe.get_doc(
			{
				"doctype": "Sales Invoice",
				"name": "TEST-FEE-0001",
				"currency": "INR",
				"student": "TEST-1",
				"student_name": "Test Student",
				"posting_date": "2026-04-01",
				"due_date": "2026-04-10",
				"total": 900,
				"discount_amount": 45,
				"total_advance": 300,
				"custom_allocated_amount": 400,
				"custom_previous_outstanding_amount": 50,
				"custom_net_payable": 505,
				"items": [
					{
						"idx": 1,
						"item_code": "Test Fee",
						"price_list_rate": 1000,
						"discount_percentage": 10,
						"discount_amount": 100,
						"rate": 900,
						"amount": 900,
					}
				],
				**values,
			}
		)
		html = frappe.render_template(get_html(name), {"doc": invoice})
		items = html[html.index("<thead>") : html.index("</tbody>")]
		return {
			"html": html,
			"columns": cells(items)[0],
			"lines": cells(items)[1:],
			"totals": cells(html[html.index("</tbody>") :]),
		}


def cells(html):
	"""The text of every table cell, row by row."""
	return [
		[frappe.utils.strip_html(cell).strip() for cell in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S)]
		for row in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S)
	]

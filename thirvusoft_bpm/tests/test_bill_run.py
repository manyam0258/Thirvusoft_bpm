"""BILL-21: installment type and Full Year discount flow Fee Schedule -> Sales Invoice; the cost center
comes from the Fee Structure (set there by the client) and is left untouched.

Run only on an empty test site, never on a site with production data:
    bench --site fkslive-unittest run-tests --app thirvusoft_bpm --module thirvusoft_bpm.tests.test_bill_run

Invoices are made with Education's create_sales_invoice, not generate_fees: generate_fees catches every
error and rolls the whole transaction back, which would hide failures and drop the test data.
"""

import json
from unittest.mock import patch

import frappe
from education.education.doctype.fee_schedule.fee_schedule import create_sales_invoice, get_fee_structure
from education.education.test_utils import (
	DEFAULT_ACADEMIC_YEAR,
	create_academic_term,
	create_academic_year,
	create_fee_category,
	create_program,
	create_program_enrollment,
	create_student,
	create_student_group,
)
from frappe.tests import IntegrationTestCase as FrappeTestCase
from frappe.utils import add_days, flt, nowdate

from thirvusoft_bpm.patches.v15_1 import set_bill_run_company_defaults
from thirvusoft_bpm.thirvusoft_bpm.custom.py import bill_run
from thirvusoft_bpm.tests.utils import ensure_production_only_fields
from thirvusoft_bpm.thirvusoft_bpm.custom.py.fee_structure import make_fee_schedule

COMPANY = "_Test Company"
PROGRAM = "_BILL21 Class"
GROUP = "_BILL21 Group"
FEE_CATEGORY = "_BILL21 Tuition"
TERM_AMOUNT = 1000


def get_or_create(doctype, filters, values):
	name = frappe.db.get_value(doctype, filters)
	if name:
		return name
	return frappe.get_doc({"doctype": doctype, **filters, **values}).insert().name


class TestBillRun(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		ensure_production_only_fields()  # first: its DDL commits
		abbr = frappe.db.get_value("Company", COMPANY, "abbr")

		create_academic_year()
		create_academic_term(term_start_date="2023-04-01", term_end_date="2023-09-30")
		create_program(PROGRAM)
		create_fee_category(FEE_CATEGORY)
		# No portal user (and no welcome email) for the test student.
		frappe.db.set_single_value("Education Settings", "user_creation_skip", 1)
		cls.student = create_student(first_name="Bill", last_name="Run", student_email_id="bill21@example.com")
		if not frappe.db.exists("Program Enrollment", {"student": cls.student.name, "program": PROGRAM}):
			create_program_enrollment(student_name=cls.student.name, program=PROGRAM, submit=1)
		create_student_group(student_group_name=GROUP, program=PROGRAM)

		cls.debtors = frappe.db.get_value("Company", COMPANY, "default_receivable_account")
		cls.debtors_full_year = get_or_create(
			"Account",
			{"company": COMPANY, "account_number": "1952"},
			{
				"account_name": "Debtors Full Year",
				"parent_account": f"Accounts Receivable - {abbr}",
				"account_type": "Receivable",
			},
		)
		cls.fees_full_year = get_or_create(
			"Account",
			{"company": COMPANY, "account_number": "1951"},
			{"account_name": "Fees Full Year", "parent_account": f"Current Assets - {abbr}"},
		)
		# Stands in for a new "FY 2027" center that the client sets on the structure (not the company default).
		cls.structure_cost_center = get_or_create(
			"Cost Center",
			{"company": COMPANY, "cost_center_name": "_BILL21 Tuition"},
			{"parent_cost_center": f"{COMPANY} - {abbr}", "is_group": 0},
		)

		cls.full_year_structure = cls.make_structure("Full Year", cls.debtors_full_year, 3 * TERM_AMOUNT)
		cls.term_structure = cls.make_structure("Installment I", cls.debtors, TERM_AMOUNT)
		cls.annual_structure = cls.make_structure(None, cls.debtors, 500)

	def setUp(self):
		frappe.db.savepoint("bill21_test")
		frappe.db.set_value(
			"Company",
			COMPANY,
			{
				"custom_full_year_discount": 5,
				"custom_full_year_discount_account": self.fees_full_year,
			},
		)
		frappe.db.set_single_value("Selling Settings", "enable_discount_accounting", 1)

	def tearDown(self):
		# Savepoint, not a full rollback: the class fixtures stay until FrappeTestCase rolls back at class end.
		frappe.db.rollback(save_point="bill21_test")

	@classmethod
	def make_structure(cls, installment, receivable_account, amount):
		doc = frappe.get_doc(
			{
				"doctype": "Fee Structure",
				"academic_year": DEFAULT_ACADEMIC_YEAR,
				"program": PROGRAM,
				"company": COMPANY,
				"receivable_account": receivable_account,
				"cost_center": cls.structure_cost_center,
				"custom_installment": installment,
				"components": [{"fees_category": FEE_CATEGORY, "amount": amount, "total": amount}],
			}
		).insert()
		doc.submit()
		return doc

	def make_schedule(self, structure, installment_type=None, discount=None):
		doc = get_fee_structure(structure.name)
		doc.due_date = add_days(nowdate(), 2)
		if installment_type:
			doc.custom_installment_type = installment_type
		if discount is not None:
			doc.custom_full_year_discount = discount
		doc.append("student_groups", {"student_group": GROUP})
		doc.save()
		return doc

	def make_invoice(self, schedule):
		schedule.submit()
		return frappe.get_doc("Sales Invoice", create_sales_invoice(schedule.name, self.student.name))

	# ------------------------------------------------------------ Fee Schedule

	def test_full_year_schedule_takes_type_and_discount(self):
		schedule = self.make_schedule(self.full_year_structure)
		self.assertEqual(schedule.custom_installment_type, "Full Year")
		self.assertEqual(flt(schedule.custom_full_year_discount), 5)
		self.assertEqual(schedule.cost_center, self.structure_cost_center)

	def test_term_schedule_needs_a_type_before_submit(self):
		schedule = self.make_schedule(self.term_structure)
		self.assertFalse(schedule.custom_installment_type)
		with self.assertRaises(frappe.ValidationError):
			schedule.submit()

	def test_term_schedules_keep_structure_cost_center(self):
		for installment in ("Installment I", "Installment II", "Installment III"):
			schedule = self.make_schedule(self.term_structure, installment)
			self.assertEqual(schedule.cost_center, self.structure_cost_center)
			self.assertFalse(flt(schedule.custom_full_year_discount))

	def test_discount_refused_on_term_schedule(self):
		with self.assertRaises(frappe.ValidationError):
			self.make_schedule(self.term_structure, "Installment II", discount=5)

	def test_annual_fee_schedule_unchanged(self):
		schedule = self.make_schedule(self.annual_structure)
		schedule.submit()  # no installment type needed for untagged structures
		self.assertFalse(schedule.custom_installment_type)
		self.assertEqual(schedule.cost_center, self.annual_structure.cost_center)

	def test_letterhead_comes_from_the_company(self):
		"""BILL-27: new schedules start with the letterhead that is the default for the whole site."""
		own, site_default = (self.make_letterhead(name) for name in ("_BILL27 Own", "_BILL27 Site Default"))
		frappe.db.set_value("Company", COMPANY, "default_letter_head", own)

		schedule = get_fee_structure(self.term_structure.name)
		schedule.letter_head = site_default
		schedule.due_date = add_days(nowdate(), 2)
		schedule.custom_installment_type = "Installment I"
		schedule.append("student_groups", {"student_group": GROUP})
		schedule.save()
		self.assertEqual(schedule.letter_head, own)
		self.assertEqual(self.make_invoice(schedule).letter_head, own)

		# A company without a letterhead prints none, not the one of another school.
		frappe.db.set_value("Company", COMPANY, "default_letter_head", None)
		schedule = self.make_schedule(self.term_structure, "Installment II")
		self.assertFalse(schedule.letter_head)

	def make_letterhead(self, name):
		# db_insert: a normal insert makes the first letterhead of an empty site its default for all tests.
		values = {"name": name, "letter_head_name": name, "source": "HTML", "content": name}
		frappe.get_doc({"doctype": "Letter Head", **values}).db_insert()
		return name

	# ------------------------------------------------------------ Sales Invoice

	def test_full_year_invoice(self):
		invoice = self.make_invoice(self.make_schedule(self.full_year_structure))
		self.assertEqual(invoice.custom_installment_type, "Full Year")
		self.assertEqual(invoice.debit_to, self.debtors_full_year)
		self.assertEqual(invoice.cost_center, self.structure_cost_center)
		self.assertEqual(invoice.apply_discount_on, "Grand Total")
		self.assertEqual(flt(invoice.additional_discount_percentage), 5)
		self.assertEqual(invoice.additional_discount_account, self.fees_full_year)
		self.assertEqual(flt(invoice.grand_total), 2850)  # 3 terms x 1000, less 5%

		invoice.submit()
		gl = {
			row.account: row
			for row in frappe.get_all(
				"GL Entry",
				filters={"voucher_no": invoice.name, "is_cancelled": 0},
				fields=["account", "debit", "credit", "cost_center"],
			)
		}
		self.assertEqual(flt(gl[self.debtors_full_year].debit), 2850)
		self.assertEqual(flt(gl[self.fees_full_year].debit), 150)
		self.assertEqual(gl[self.debtors_full_year].cost_center, self.structure_cost_center)

	def test_term_invoice_has_no_discount(self):
		invoice = self.make_invoice(self.make_schedule(self.term_structure, "Installment II"))
		self.assertEqual(invoice.custom_installment_type, "Installment II")
		self.assertEqual(invoice.debit_to, self.debtors)
		self.assertEqual(invoice.cost_center, self.structure_cost_center)
		self.assertFalse(flt(invoice.additional_discount_percentage))
		self.assertEqual(flt(invoice.grand_total), TERM_AMOUNT)

	def test_manual_invoice_untouched(self):
		invoice = frappe.new_doc("Sales Invoice")
		invoice.company = COMPANY
		invoice.customer = frappe.db.get_value("Student", self.student.name, "customer")
		invoice.append("items", {"item_code": FEE_CATEGORY, "qty": 1, "rate": 100})
		bill_run.sales_invoice_before_validate(invoice)
		self.assertFalse(invoice.additional_discount_percentage)
		self.assertFalse(invoice.custom_installment_type)

	# ------------------------------------------------------------ Create Fee Schedule dialog

	def test_dialog_rows_carry_installment_type(self):
		due = add_days(nowdate(), 5)
		dialog_values = {
			"distribution": [
				{"idx": 1, "due_date": due, "amount": TERM_AMOUNT, "installment_type": "Installment II"},
				{"idx": 2, "due_date": due, "amount": TERM_AMOUNT, "installment_type": "Installment III"},
			],
			"student_groups": [{"student_group": GROUP}],
		}
		before = set(frappe.get_all("Fee Schedule", pluck="name"))
		make_fee_schedule(
			self.term_structure.name,
			json.dumps(dialog_values),
			[c.as_dict() for c in self.term_structure.components],
			self.term_structure.total_amount,
		)
		created = frappe.get_all(
			"Fee Schedule",
			filters={"name": ["not in", list(before) or [""]]},
			fields=["custom_installment_type", "cost_center", "naming_series"],
		)
		self.assertEqual(
			sorted((s.custom_installment_type, s.cost_center) for s in created),
			[
				("Installment II", self.structure_cost_center),
				("Installment III", self.structure_cost_center),
			],
		)
		# v16 copies fields that are "No Copy" in the target: the schedule must keep its own series
		own_series = frappe.get_meta("Fee Schedule").get_field("naming_series").options.split("\n")
		self.assertNotIn(self.term_structure.naming_series, own_series)
		self.assertTrue(all(s.naming_series in own_series for s in created), created)

	def test_dialog_rejects_unknown_installment_type(self):
		dialog_values = {
			"distribution": [{"idx": 1, "due_date": add_days(nowdate(), 5), "amount": 1, "installment_type": "Term 9"}],
			"student_groups": [{"student_group": GROUP}],
		}
		with self.assertRaises(frappe.ValidationError):
			make_fee_schedule(self.term_structure.name, json.dumps(dialog_values), [], 1)

	def test_suggested_installment_type(self):
		suggest = bill_run.get_suggested_installment_type
		self.assertEqual(suggest(self.full_year_structure.name), "Full Year")
		self.assertIsNone(suggest(self.annual_structure.name))
		self.assertEqual(suggest(self.term_structure.name), "Installment I")
		self.make_schedule(self.term_structure, "Installment I")
		self.assertEqual(suggest(self.term_structure.name), "Installment II")

	# ------------------------------------------------------------ Patch

	def test_patch_sets_defaults_and_keeps_existing_values(self):
		frappe.db.set_value(
			"Company", COMPANY, {"custom_full_year_discount": 0, "custom_full_year_discount_account": None}
		)
		with patch.object(set_bill_run_company_defaults, "sync_customizations"):  # DDL would commit
			set_bill_run_company_defaults.execute()
		values = frappe.db.get_value(
			"Company", COMPANY, ["custom_full_year_discount", "custom_full_year_discount_account"], as_dict=True
		)
		self.assertEqual(flt(values.custom_full_year_discount), 5)
		self.assertEqual(values.custom_full_year_discount_account, self.fees_full_year)

		frappe.db.set_value("Company", COMPANY, "custom_full_year_discount", 4)
		with patch.object(set_bill_run_company_defaults, "sync_customizations"):
			set_bill_run_company_defaults.execute()
		self.assertEqual(flt(frappe.db.get_value("Company", COMPANY, "custom_full_year_discount")), 4)

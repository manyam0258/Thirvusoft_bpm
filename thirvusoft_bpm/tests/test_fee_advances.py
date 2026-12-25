"""BILL-29: advances and previous dues on the installment bills.

Ledger of the test family: previous dues or credit on the Outstanding Receivable Account, receipts on the
advance account of the Company. Everything is rolled back after each test.
"""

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
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, flt, nowdate

from thirvusoft_bpm.tests.utils import ensure_production_only_fields
from thirvusoft_bpm.thirvusoft_bpm.custom.py import fee_advances
from thirvusoft_bpm.thirvusoft_bpm.custom.py.sales_invoice import update_advance

COMPANY = "_Test Company"
PROGRAM = "_BILL29 Class"
GROUP = "_BILL29 Group"
FEE = "_BILL29 Fee"
TERM = 1000
YEAR = 3000


def get_or_create(doctype, filters, values):
	name = frappe.db.get_value(doctype, filters)
	return name or frappe.get_doc({"doctype": doctype, **filters, **values}).insert().name


class TestFeeAdvances(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		ensure_production_only_fields()  # first: its DDL commits
		cls.abbr = frappe.db.get_value("Company", COMPANY, "abbr")
		create_academic_year()
		create_academic_term(term_start_date="2023-04-01", term_end_date="2023-09-30")
		create_program(PROGRAM)
		create_fee_category(FEE)
		frappe.db.set_single_value("Education Settings", "user_creation_skip", 1)
		frappe.db.set_single_value("Education Settings", "create_so", 0)
		frappe.db.set_single_value("Education Settings", "auto_submit_sales_invoice", 0)
		cls.students = [cls.make_student(name) for name in ("Devi", "Esha", "Farid")]
		create_student_group(student_group_name=GROUP, program=PROGRAM)
		cls.devi, cls.esha, cls.farid = cls.students
		cls.group_students = set(
			frappe.get_all("Student Group Student", {"parent": GROUP, "active": 1}, pluck="student")
		)

		cls.dues = frappe.db.get_value("Company", COMPANY, "default_receivable_account")
		cls.full_year_debtors = cls.make_account("_BILL29 Full Year", "Accounts Receivable", "Receivable")
		cls.advances = cls.make_account("_BILL29 Fee Advances", "Accounts Receivable", "Receivable")
		cls.exam_fees = cls.make_account("_BILL29 Exam Fees", "Accounts Receivable", "Receivable")
		cls.cash = frappe.db.get_value(
			"Account", {"company": COMPANY, "account_type": ["in", ["Cash", "Bank"]], "is_group": 0}
		)
		cls.income = frappe.db.get_value("Company", COMPANY, "default_income_account")
		cls.cost_center = frappe.db.get_value("Company", COMPANY, "cost_center")
		cls.term_structure = cls.make_structure("Installment I", cls.dues, TERM)
		cls.full_year_structure = cls.make_structure("Full Year", cls.full_year_debtors, YEAR)
		cls.annual_structure = cls.make_structure(None, cls.dues, 500)

	def setUp(self):
		frappe.db.savepoint("bill29_test")
		self.set_company()

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="bill29_test")

	# ------------------------------------------------------------ fixtures

	@classmethod
	def make_student(cls, first_name):
		email = f"{first_name.lower()}29@example.com"
		student = create_student(first_name=first_name, last_name="Advance", student_email_id=email)
		if not frappe.db.exists("Program Enrollment", {"student": student.name, "program": PROGRAM}):
			create_program_enrollment(student_name=student.name, program=PROGRAM, submit=1)
		if not frappe.db.get_value("Student", student.name, "customer"):
			frappe.get_doc("Student", student.name).set_missing_customer_details()
		student.customer = frappe.db.get_value("Student", student.name, "customer")
		return student

	@classmethod
	def make_account(cls, name, parent, account_type):
		return get_or_create(
			"Account",
			{"company": COMPANY, "account_name": name},
			{"parent_account": f"{parent} - {cls.abbr}", "account_type": account_type},
		)

	@classmethod
	def make_structure(cls, installment, account, amount):
		doc = frappe.get_doc(
			{
				"doctype": "Fee Structure",
				"academic_year": DEFAULT_ACADEMIC_YEAR,
				"program": PROGRAM,
				"company": COMPANY,
				"receivable_account": account,
				"cost_center": cls.cost_center,
				"custom_installment": installment,
				"components": [{"fees_category": FEE, "amount": amount, "total": amount}],
			}
		).insert()
		doc.submit()
		return doc

	def set_company(self, **values):
		frappe.db.set_value(
			"Company",
			COMPANY,
			{
				"enable_prevoius_amount": 1,
				"outstanding_receivable_account": self.dues,
				"book_advance_payments_in_separate_party_account": 1,
				"default_advance_received_account": self.advances,
				"custom_excess_fees_paid_account": self.advances,
				"custom_full_year_discount": 0,
				**values,
			},
		)
		frappe.clear_document_cache("Company", COMPANY)

	def make_schedule(self, structure=None, installment="Installment I", posting_date=None):
		doc = get_fee_structure((structure or self.term_structure).name)
		doc.posting_date = posting_date or nowdate()
		doc.due_date = add_days(nowdate(), 10)
		doc.custom_installment_type = installment
		doc.append("student_groups", {"student_group": GROUP})
		doc.save()
		doc.submit()
		return doc

	def make_draft(self, student=None, schedule=None):
		schedule = schedule or self.make_schedule()
		return frappe.get_doc(
			"Sales Invoice", create_sales_invoice(schedule.name, (student or self.devi).name)
		)

	def receive(self, amount, account=None, student=None, order=None, days_ago=0):
		"""Receipt that is not matched to a bill. ERPNext books it on the advance account of the Company, so
		for another account the setting is changed for this one receipt, as accounts do it."""
		if account == self.dues:
			self.set_company(book_advance_payments_in_separate_party_account=0)
		elif account:
			self.set_company(default_advance_received_account=account)
		student = student or self.devi
		date = add_days(nowdate(), -days_ago)
		doc = frappe.get_doc(
			{
				"doctype": "Payment Entry",
				"payment_type": "Receive",
				"company": COMPANY,
				"posting_date": date,
				"party_type": "Customer",
				"party": student.customer,
				"paid_from": account or self.advances,
				"paid_to": self.cash,
				"paid_amount": amount,
				"received_amount": amount,
				"reference_no": "BILL29",
				"reference_date": date,
			}
		)
		if order:
			doc.append(
				"references",
				{"reference_doctype": "Sales Order", "reference_name": order, "allocated_amount": amount},
			)
		doc.insert()
		doc.submit()
		self.assertEqual(doc.paid_from, account or self.advances)
		if account:
			self.set_company()
		return doc

	def book(self, account, debit=0, credit=0, student=None, is_advance="No"):
		"""Journal entry on the account of the family, against income."""
		party = {"party_type": "Customer", "party": (student or self.devi).customer, "is_advance": is_advance}
		doc = frappe.get_doc(
			{
				"doctype": "Journal Entry",
				"company": COMPANY,
				"posting_date": nowdate(),
				"accounts": [
					{
						"account": account,
						"debit_in_account_currency": debit,
						"credit_in_account_currency": credit,
						"cost_center": self.cost_center,
						**party,
					},
					{
						"account": self.income,
						"debit_in_account_currency": credit,
						"credit_in_account_currency": debit,
						"cost_center": self.cost_center,
					},
				],
			}
		).insert()
		with patch.object(frappe.db, "commit", lambda: None):  # our Journal Entry hook commits
			doc.submit()
		return doc

	def make_order(self, year=None):
		"""Full Year order of the family for the year (BILL-22), as Education makes it."""
		schedule = self.make_schedule(self.full_year_structure, "Full Year")
		if year:
			frappe.db.set_value("Fee Schedule", schedule.name, "academic_year", year)
		order = frappe.get_doc(
			{
				"doctype": "Sales Order",
				"company": COMPANY,
				"customer": self.devi.customer,
				"transaction_date": nowdate(),
				"delivery_date": add_days(nowdate(), 10),
				"fee_schedule": schedule.name,
				"items": [{"item_code": FEE, "qty": 1, "rate": YEAR}],
			}
		).insert()
		order.submit()
		return order.name

	def get_balance(self, account, student=None):
		entry = frappe.qb.DocType("GL Entry")
		rows = (
			frappe.qb.from_(entry)
			.select(entry.debit, entry.credit)
			.where(entry.account == account)
			.where(entry.party == (student or self.devi).customer)
			.where(entry.is_cancelled == 0)
		).run()
		return sum(flt(debit) - flt(credit) for debit, credit in rows)

	def assertBill(self, invoice, advance, previous, net):
		self.assertEqual(flt(invoice.total_advance), advance)
		self.assertEqual(sum(flt(row.allocated_amount) for row in invoice.advances), advance)
		self.assertEqual(flt(invoice.custom_previous_outstanding_amount), previous)
		self.assertEqual(flt(invoice.custom_net_payable), net)

	# ------------------------------------------------------------ advances on the draft

	def test_draft_has_the_advance_at_once(self):
		receipt = self.receive(400)
		invoice = self.make_draft()
		self.assertBill(invoice, advance=400, previous=0, net=600)
		self.assertEqual(invoice.advances[0].reference_name, receipt.name)
		self.assertEqual(flt(invoice.outstanding_amount), 600)
		self.assertEqual(flt(invoice.payment_schedule[0].payment_amount), 600)
		self.assertTrue(invoice.allocate_advances_automatically)

	def test_submit_moves_the_advance_to_the_bill(self):
		self.receive(400)
		invoice = self.make_draft()
		invoice.submit()
		invoice.reload()
		self.assertBill(invoice, advance=400, previous=0, net=600)
		self.assertEqual(self.get_balance(self.advances), 0)
		self.assertEqual(self.get_balance(self.dues), 600)

	def test_credit_on_the_dues_account_is_deducted_once(self):
		self.receive(300, account=self.dues)
		invoice = self.make_draft()
		self.assertBill(invoice, advance=0, previous=-300, net=700)
		invoice.submit()
		invoice.reload()
		self.assertBill(invoice, advance=0, previous=-300, net=700)

	def test_previous_dues_and_advance_together(self):
		self.book(self.dues, debit=250)
		self.receive(400)
		self.assertBill(self.make_draft(), advance=400, previous=250, net=850)

	def test_more_advance_than_the_bill(self):
		self.receive(700, days_ago=2)
		self.receive(800)
		invoice = self.make_draft()
		self.assertBill(invoice, advance=TERM, previous=0, net=0)
		self.assertEqual([flt(row.allocated_amount) for row in invoice.advances], [700, 300])
		invoice.submit()
		self.assertEqual(self.get_balance(self.advances), -500)

	def test_journal_entry_on_the_advance_account(self):
		self.book(self.advances, credit=150, is_advance="Yes")
		self.book(self.dues, credit=70, is_advance="Yes")
		self.assertBill(self.make_draft(), advance=150, previous=-70, net=780)

	def test_later_receipt_counts_when_the_draft_is_saved_or_submitted(self):
		self.receive(100)
		invoice = self.make_draft()
		self.receive(200)
		invoice.save()
		self.assertBill(invoice, advance=300, previous=0, net=700)
		self.receive(50)
		invoice.submit()
		self.assertEqual(flt(invoice.total_advance), 350)

	def test_button_of_erpnext_cannot_deduct_the_credit_twice(self):
		self.receive(300, account=self.dues)
		invoice = self.make_draft()
		invoice.allocate_advances_automatically = 0
		invoice.set_advances()  # "Get Advances Received"
		self.assertEqual(len(invoice.advances), 1)
		with self.assertRaisesRegex(frappe.ValidationError, "Previous Outstanding Amount"):
			invoice.save()
		invoice.reload()
		invoice.allocate_advances_automatically = 1
		invoice.save()
		self.assertBill(invoice, advance=0, previous=-300, net=700)

	def test_tick_box_off_stays_off(self):
		self.receive(400)
		invoice = self.make_draft()
		invoice.allocate_advances_automatically = 0
		invoice.set("advances", [])
		invoice.save()
		self.assertFalse(invoice.allocate_advances_automatically)
		self.assertEqual(flt(invoice.total_advance), 0)

	def test_other_money_and_other_families_are_left_alone(self):
		self.receive(400, account=self.exam_fees)
		self.receive(400, student=self.esha)
		self.assertBill(self.make_draft(), advance=0, previous=0, net=TERM)

	def test_full_year_takes_no_advance(self):
		self.receive(400)
		schedule = self.make_schedule(self.full_year_structure, "Full Year")
		invoice = self.make_draft(schedule=schedule)
		self.assertBill(invoice, advance=0, previous=0, net=YEAR)
		invoice.allocate_advances_automatically = 1  # bulk edit over all drafts
		invoice.save()
		self.assertBill(invoice, advance=0, previous=0, net=YEAR)

	def test_other_bills_keep_the_behaviour_of_erpnext(self):
		self.receive(400)
		invoice = self.make_draft(schedule=self.make_schedule(self.annual_structure, None))
		self.assertFalse(invoice.allocate_advances_automatically)
		self.assertEqual(flt(invoice.total_advance), 0)
		invoice.allocate_advances_automatically = 1
		invoice.save()
		self.assertEqual(flt(sum(row.allocated_amount for row in invoice.advances)), 400)

	def test_switch_off_leaves_previous_dues_out(self):
		self.book(self.dues, debit=250)
		self.set_company(enable_prevoius_amount=0)
		self.assertBill(self.make_draft(), advance=0, previous=0, net=TERM)

	# ------------------------------------------------------------ Full Year order (BILL-22)

	def test_money_on_the_full_year_order_is_an_advance(self):
		self.receive(YEAR, order=self.make_order())
		self.assertEqual(self.get_balance(self.advances), -YEAR)
		invoice = self.make_draft()
		self.assertBill(invoice, advance=TERM, previous=0, net=0)
		invoice.submit()
		self.assertEqual(self.get_balance(self.advances), TERM - YEAR)
		second = self.make_draft(schedule=self.make_schedule(installment="Installment II"))
		self.assertBill(second, advance=TERM, previous=0, net=0)

	def test_money_on_the_order_of_another_year_is_left_alone(self):
		year = get_or_create(
			"Academic Year",
			{"academic_year_name": "2031-2032"},
			{"year_start_date": "2031-04-01", "year_end_date": "2032-03-31"},
		)
		self.receive(YEAR, order=self.make_order(year))
		self.assertBill(self.make_draft(), advance=0, previous=0, net=TERM)

	# ------------------------------------------------------------ Company settings

	def assertStops(self, text, installment="Installment I", structure=None):
		schedule = self.make_schedule(structure, installment)
		with self.assertRaises(frappe.ValidationError) as error:
			schedule.create_fees()
		self.assertIn(text, str(error.exception))
		self.assertFalse(frappe.db.exists("Sales Invoice", {"fee_schedule": schedule.name}))
		self.assertEqual(frappe.db.get_value("Fee Schedule", schedule.name, "status"), "Invoice Pending")

	def test_no_invoices_while_a_company_setting_is_off(self):
		for setting, value, text in (
			("enable_prevoius_amount", 0, "Enable Previous Amount"),
			("outstanding_receivable_account", None, "Outstanding Receivable Account"),
			("book_advance_payments_in_separate_party_account", 0, "Book Advance Payments"),
			("default_advance_received_account", None, "Default Advance Received Account"),
			("default_advance_received_account", self.exam_fees, "change it back"),
		):
			with self.subTest(setting=setting, value=value):
				self.set_company(**{setting: value})
				self.assertStops(text)

	def test_all_problems_are_named_at_once(self):
		self.set_company(enable_prevoius_amount=0, default_advance_received_account=None)
		problems = fee_advances.get_setup_problems(COMPANY, "Installment II")
		self.assertEqual(len(problems), 2)

	def test_full_year_needs_only_previous_dues(self):
		self.set_company(default_advance_received_account=None)
		self.assertEqual(fee_advances.get_setup_problems(COMPANY, "Full Year"), [])
		self.set_company(enable_prevoius_amount=0)
		self.assertStops("Enable Previous Amount", "Full Year", self.full_year_structure)

	def test_other_bills_need_no_setting(self):
		self.set_company(enable_prevoius_amount=0, default_advance_received_account=None)
		self.assertEqual(fee_advances.get_setup_problems(COMPANY, None), [])

	def test_invoices_are_created_when_all_is_set(self):
		schedule = self.make_schedule()
		with patch.object(type(schedule).__mro__[1], "create_fees") as create:
			schedule.create_fees()
		create.assert_called_once()

	# ------------------------------------------------------------ Set Advance

	def set_advance(self, *invoices, account=None):
		names = [invoice.name for invoice in invoices]
		return update_advance(frappe.as_json(names), frappe.as_json([{"account": account or self.advances}]))

	def test_set_advance_on_an_installment(self):
		first, second = self.make_draft(), self.make_draft(self.esha)
		self.receive(400)
		result = self.set_advance(first, second)
		self.assertEqual((result["with_advance"], result["amount"], result["without"]), (1, 400, 1))
		first.reload()
		self.assertBill(first, advance=400, previous=0, net=600)
		self.assertTrue(first.allocate_advances_automatically)

	def test_set_advance_twice_changes_nothing(self):
		self.receive(400)
		invoice = self.make_draft()
		self.set_advance(invoice)
		self.set_advance(invoice)
		invoice.reload()
		self.assertBill(invoice, advance=400, previous=0, net=600)
		self.assertEqual(len(invoice.advances), 1)

	def test_set_advance_from_another_account_stays(self):
		self.receive(400)
		self.receive(150, account=self.exam_fees)
		invoice = self.make_draft()
		self.set_advance(invoice, account=self.exam_fees)
		invoice.reload()
		self.assertBill(invoice, advance=150, previous=0, net=850)
		self.assertFalse(invoice.allocate_advances_automatically)
		invoice.submit()
		self.assertEqual(flt(invoice.total_advance), 150)
		self.assertEqual(self.get_balance(self.advances), -400)

	def test_set_advance_refuses_the_dues_account(self):
		invoice = self.make_draft()
		with self.assertRaisesRegex(frappe.ValidationError, "Previous Outstanding Amount"):
			self.set_advance(invoice, account=self.dues)

	def test_set_advance_names_what_it_skips(self):
		self.receive(400)
		draft, submitted = self.make_draft(), self.make_draft(self.esha)
		submitted.submit()
		offer = self.make_draft(schedule=self.make_schedule(self.full_year_structure, "Full Year"))
		result = self.set_advance(draft, submitted, offer)
		self.assertEqual(result["with_advance"], 1)
		self.assertEqual([row["invoice"] for row in result["skipped"]], [submitted.name, offer.name])

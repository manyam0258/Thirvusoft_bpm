"""The test family of the fee tests: structures, schedules, receipts and journal entries.

Ledger: previous dues or credit on the Outstanding Receivable Account, receipts on the advance account of the
Company. Everything is rolled back after each test.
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
from frappe.tests import IntegrationTestCase as FrappeTestCase
from frappe.utils import add_days, nowdate

from thirvusoft_bpm.tests.utils import ensure_production_only_fields

COMPANY = "_Test Company"
PROGRAM = "_BILL29 Class"
GROUP = "_BILL29 Group"
FEE = "_BILL29 Fee"
TERM = 1000
YEAR = 3000


def get_or_create(doctype, filters, values):
	name = frappe.db.get_value(doctype, filters)
	return name or frappe.get_doc({"doctype": doctype, **filters, **values}).insert().name


class FeeTestCase(FrappeTestCase):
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

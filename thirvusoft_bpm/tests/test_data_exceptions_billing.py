"""RPT-01: the billing and payment checks. Most states are written with db_insert(): submitted invoices,
ledger rows and receipts are slow to build with real documents, and the checks only read. TestRealBills runs
the checks on invoices made by a fee schedule.

Run only on an empty test site, never on a site with production data:
    bench --site fkslive-unittest run-tests --app thirvusoft_bpm --skip-test-records \
        --module thirvusoft_bpm.tests.test_data_exceptions_billing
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
from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return
from frappe.tests import IntegrationTestCase as FrappeTestCase
from frappe.utils import add_days, formatdate, getdate, now_datetime, nowdate

from thirvusoft_bpm.tests.utils import ensure_production_only_fields
from thirvusoft_bpm.thirvusoft_bpm.data_exceptions import bills, common, register, registry, setup

YEAR = "_EXC Year Now"
OLD_YEAR = "_EXC Year Old"  # overlaps YEAR by some days
SCHOOL = "_EXCA"
GRADE = "_EXC Grade II"
KG = "_EXC LKG"
COMPANY = "_EXC Company A"
FEES = "_EXC Fees A"
MEMO = "_EXC Memo A"  # receivable account of the Full Year structure
OTHER_ACCOUNT = "_EXC Other"
TUITION = "_EXC Tuition - Grade II"
TRANSPORT = "_EXC Transport - Grade II"
TERM_STRUCTURE = "_EXC FS Term"
FY_STRUCTURE = "_EXC FS Full Year"
ANNUAL_STRUCTURE = "_EXC FS Annual"
FIRST, SECOND, THIRD = "Installment I", "Installment II", "Installment III"
FY = "Full Year"
RUN_I, RUN_II = 150, 60  # days ago
CODES = ["B1", "B2", "B3", "B5", "P1", "P2", "P3"]


def day(days_ago):
	return getdate(add_days(nowdate(), -days_ago))


def insert(doctype, name=None, **values):
	doc = frappe.get_doc(
		{"doctype": doctype, "creation": now_datetime(), "modified": now_datetime(), **values}
	)
	doc.name = name or f"_EXC-{frappe.generate_hash(length=10)}"
	doc.db_insert()
	for child in doc.get_all_children():
		child.name = f"_EXC-{frappe.generate_hash(length=10)}"
		child.parent = doc.name
		child.db_insert()
	return doc


class TestBillingAndPaymentChecks(FrappeTestCase):
	def setUp(self):
		frappe.db.savepoint("exc_bill_test")
		self.counter = 0
		for name, start, end in ((OLD_YEAR, 500, 190), (YEAR, 200, -165)):
			insert(
				"Academic Year",
				name,
				academic_year_name=name,
				year_start_date=day(start),
				year_end_date=day(end),
			)
		insert(
			"Company",
			COMPANY,
			company_name=COMPANY,
			abbr="_EXCA",
			custom_fees_account=FEES,
			default_receivable_account=OTHER_ACCOUNT,
		)
		self.structure(TERM_STRUCTURE, FIRST, FEES, [(TRANSPORT, 300), (TUITION, 900)])
		self.structure(FY_STRUCTURE, FY, MEMO, [(TUITION, 2700)])
		self.structure(ANNUAL_STRUCTURE, None, FEES, [("_EXC Annual", 500)])

	def tearDown(self):
		frappe.db.rollback(save_point="exc_bill_test")

	# ------------------------------------------------------------ helpers

	def structure(self, name, installment, account, components, docstatus=1):
		insert(
			"Fee Structure",
			name,
			company=COMPANY,
			docstatus=docstatus,
			custom_installment=installment,
			receivable_account=account,
			components=[{"fees_category": item, "amount": amount} for item, amount in components],
		)

	def schedule(self, installment, structure=TERM_STRUCTURE, year=YEAR):
		name = f"_EXC-FSH {year} {structure} {installment}"
		if not frappe.db.exists("Fee Schedule", name):
			insert(
				"Fee Schedule",
				name,
				academic_year=year,
				program=GRADE,
				fee_structure=structure,
				custom_installment_type=installment,
				company=COMPANY,
				docstatus=1,
			)
		return name

	def student(self, school=SCHOOL, customer=None):
		self.counter += 1
		name = f"_EXC-S{self.counter}"
		insert(
			"Student",
			name,
			first_name=name,
			student_name=f"_EXC Student {self.counter}",
			student_email_id=f"_exc{self.counter}@example.com",
			customer=self.customer(name) if customer is None else customer,
			edu_branch=school,
			enabled=1,
		)
		return name

	@staticmethod
	def customer(student):
		return student.replace("-S", "-C")

	def enroll(self, student, days_ago=180, program=GRADE, year=YEAR, **values):
		return insert(
			"Program Enrollment",
			student=student,
			program=program,
			academic_year=year,
			enrollment_date=day(days_ago),
			creation=f"{day(days_ago)} 10:00:00",
			**{"docstatus": 1, **values},
		).name

	def invoice(
		self,
		student,
		installment=None,
		days_ago=RUN_I,
		total=1000,
		items=(TUITION,),
		schedule=None,
		made=None,
		**values,
	):
		values = {
			"customer": self.customer(student),
			"company": COMPANY,
			"debit_to": FEES,
			"docstatus": 1,
			"outstanding_amount": 0,
			**values,
		}
		return insert(
			"Sales Invoice",
			values.pop("name", None),
			student=student,
			custom_installment_type=installment,
			posting_date=day(days_ago),
			creation=f"{day(days_ago if made is None else made)} 10:00:00",
			grand_total=total,
			fee_schedule=schedule,
			items=[{"item_code": item, "qty": 1, "amount": total} for item in items],
			**values,
		).name

	def bill(self, student, installment, days_ago=None, **values):
		"""An invoice of a fee schedule run."""
		if days_ago is None:
			days_ago = {FIRST: RUN_I, SECOND: RUN_II}[installment]
		values.setdefault("schedule", self.schedule(installment))
		return self.invoice(student, installment, days_ago, **values)

	def full_year(self, student, **values):
		values.setdefault("schedule", self.schedule(FY, FY_STRUCTURE))
		values.setdefault("debit_to", MEMO)
		return self.invoice(student, FY, total=values.pop("total", 2700), **values)

	def classmates(self, count, installments=(FIRST, SECOND)):
		"""Students billed for every run, so that the class counts as billed."""
		for _ in range(count):
			student = self.student()
			self.enroll(student)
			for installment in installments:
				self.bill(student, installment)

	def find(self, code, days=None):
		check = registry.get_checks()[code]
		return check.find(check.days if days is None else days)

	def by_reference(self, code, days=None):
		return {(row.reference_name, row.part): row.problem for row in self.find(code, days)}

	# ------------------------------------------------------------ registration and common

	def test_checks_are_registered(self):
		checks = registry.get_checks()
		self.assertEqual(
			{code: (checks[code].area, checks[code].severity, checks[code].days) for code in CODES},
			{
				"B1": ("Billing", "High", 7),
				"B2": ("Billing", "High", 0),
				"B3": ("Billing", "Medium", 7),
				"B5": ("Billing", "Medium", 0),
				"P1": ("Payments", "High", 0),
				"P2": ("Payments", "Medium", 2),
				"P3": ("Payments", "High", 7),
			},
		)
		for code in CODES:
			self.assertEqual(checks[code].roles, ("Accounts User", "Accounts Manager"))

	def test_no_data_no_rows(self):
		self.enroll(self.student(customer=""))
		insert("Sales Invoice", student="_EXC-S1", docstatus=0, posting_date=day(30))  # no items, no company
		insert("Fee Structure", "_EXC FS Empty", docstatus=1, custom_installment=FIRST, company=COMPANY)
		for code in CODES:
			with self.subTest(code=code):
				self.assertEqual(self.find(code), [])

	def test_tuition_items(self):
		self.structure("_EXC FS Draft", SECOND, FEES, [("_EXC Draft Head", 5)], docstatus=0)
		self.structure("_EXC FS Item", THIRD, FEES, [])
		insert(
			"Fee Component",
			parent="_EXC FS Item",
			parenttype="Fee Structure",
			parentfield="components",
			fees_category="_EXC Head",
			item="_EXC Coaching",
			amount=10,
		)

		self.assertEqual(bills.get_tuition_items(), {TUITION, "_EXC Tuition", "_EXC Coaching"})

	def test_cancelled_by_credit_note(self):
		student = self.student()
		full, split, partial, draft, free = (self.invoice(student, FIRST, total=t) for t in (100,) * 4 + (0,))
		for invoice, total, docstatus in (
			(full, -99, 1),
			(split, -50, 1),
			(split, -49, 1),
			(partial, -98, 1),
			(draft, -100, 0),
		):
			self.invoice(student, total=total, return_against=invoice, is_return=1, docstatus=docstatus)

		self.assertEqual(
			bills.get_cancelled_by_credit_note([full, split, partial, draft, free]), {full, split}
		)

	def test_invoices_of_a_year(self):
		student = self.student()
		scheduled = self.bill(student, FIRST, days_ago=195)  # a schedule counts, whatever the date
		manual = self.invoice(student, days_ago=189)
		self.invoice(student, days_ago=190)  # still the old year
		self.invoice(student, days_ago=10, schedule=self.schedule(FIRST, year=OLD_YEAR))
		self.invoice(student, docstatus=2)
		self.invoice("", customer="_EXC-C1")

		self.assertEqual({i.name for i in bills.get_student_invoices(YEAR)}, {scheduled, manual})

	def test_year_of_a_manual_invoice(self):
		"""The posting date decides; the enrollment only on days that two years share (day 200 to 190)."""
		student = self.student()
		old = self.enroll(student, days_ago=450, year=OLD_YEAR)
		new = self.enroll(student)
		overlap_new = self.invoice(student, days_ago=195, program_enrollment=new)
		overlap_none = self.invoice(student, days_ago=195)
		overlap_gone = self.invoice(student, days_ago=195, program_enrollment="_EXC-Gone")
		overlap_old = self.invoice(student, days_ago=195, program_enrollment=old)
		# Made before the new enrollment existed.
		first_bill = self.invoice(student, FIRST, days_ago=150, program_enrollment=old)
		# Backdated, after the new enrollment was made.
		last_bill = self.invoice(student, THIRD, days_ago=300, program_enrollment=new)

		self.assertEqual({i.name for i in bills.get_student_invoices(YEAR)}, {overlap_new, first_bill})
		self.assertEqual(
			{i.name for i in bills.get_student_invoices(OLD_YEAR)},
			{overlap_none, overlap_gone, overlap_old, last_bill},
		)

	def test_b3_year_of_a_manual_draft(self):
		student = self.student()
		old = self.enroll(student, days_ago=450, year=OLD_YEAR)
		new = self.enroll(student)
		submitted = self.bill(student, FIRST)
		drafts = [
			self.invoice(student, FIRST, days_ago=195, docstatus=0, program_enrollment=new),
			self.invoice(student, FIRST, days_ago=150, docstatus=0, program_enrollment=old),
		]
		of_last_year = self.invoice(student, FIRST, days_ago=300, docstatus=0, program_enrollment=new)

		rows = self.by_reference("B3")

		for draft in drafts:
			self.assertIn(f"{submitted} is already submitted", rows[draft, None])
		self.assertNotIn("already submitted", rows[of_last_year, None])

	def test_term_bills_and_runs(self):
		billed, drafted, other = self.student(), self.student(), self.student()
		for student in (billed, drafted, other):
			self.enroll(student)
		kept = self.bill(billed, FIRST)
		draft = self.bill(drafted, FIRST, docstatus=0)
		self.bill(other, FIRST, items=(TRANSPORT,))  # no tuition
		self.bill(other, FIRST, debit_to=MEMO)
		credited = self.bill(other, FIRST)
		self.invoice(other, total=-1000, return_against=credited, is_return=1)

		found = bills.get_term_bills(YEAR)

		self.assertEqual(
			{student: [i.name for i in mine] for student, mine in found.items()},
			{billed: [kept], drafted: [draft]},
		)
		# One of three billed (drafts do not count): less than half.
		self.assertEqual(bills.get_term_runs(YEAR, common.get_enrollments(YEAR)), {})

		self.bill(other, FIRST, days_ago=RUN_I - 3)
		runs = bills.get_term_runs(YEAR, common.get_enrollments(YEAR))
		self.assertEqual(runs, {(SCHOOL, GRADE): {FIRST: {"date": day(RUN_I), "company": COMPANY}}})

	def test_years_to_check(self):
		self.assertEqual(common.get_years_to_check("B1"), [YEAR])
		for name, status in (("_EXC-DE1", "Accepted"), ("_EXC-DE2", "Closed")):
			insert(
				"Data Exception",
				name,
				exception_check="B1",
				row_key=name,
				status=status,
				academic_year=OLD_YEAR if status == "Accepted" else "_EXC Gone",
			)
		self.assertEqual(common.get_years_to_check("B1"), sorted([YEAR, OLD_YEAR]))
		self.assertEqual(common.get_years_to_check("B2"), [YEAR])

	# ------------------------------------------------------------ B1

	def test_b1_installment_not_billed(self):
		self.classmates(4)
		missed = self.student()
		enrollment = self.enroll(missed)
		self.bill(missed, FIRST)

		rows = self.find("B1")

		self.assertEqual(len(rows), 1)
		row = rows[0]
		self.assertEqual(row.problem, f"{SECOND} not billed (class billed on {formatdate(day(RUN_II))}).")
		self.assertEqual(
			(row.reference_doctype, row.reference_name, row.part, row.company),
			("Program Enrollment", enrollment, SECOND, COMPANY),
		)
		self.assertEqual((row.student, row.edu_branch, row.academic_year), (missed, SCHOOL, YEAR))

	def test_b1_covered_or_not_expected(self):
		self.classmates(8)
		untyped, wrong, draft, free, late, leaving, disabled = (self.student() for _ in range(7))
		for student in (untyped, wrong, draft, free, leaving):
			self.enroll(student)
			self.bill(student, FIRST)
		# Empty or wrong type, billed by hand between the run and the next one (or after the last).
		self.invoice(untyped, days_ago=RUN_II - 1)
		self.invoice(wrong, THIRD, days_ago=RUN_II)
		self.bill(draft, SECOND, docstatus=0)
		self.bill(free, SECOND, total=0)
		self.enroll(late, days_ago=RUN_I - 10)  # after the first run
		self.bill(late, SECOND)
		insert("Transfer Certificate Request", admission_no=leaving)
		self.enroll(disabled, custom_disabled=1)

		self.assertEqual(self.find("B1"), [])

	def test_b1_bill_outside_the_period_does_not_cover(self):
		self.classmates(2)
		student = self.student()
		enrollment = self.enroll(student)
		self.invoice(student, days_ago=RUN_II - 5)  # after the second run: covers only that one
		self.invoice(student, days_ago=RUN_I + 1)  # before the first run

		self.assertEqual(
			self.by_reference("B1"),
			{(enrollment, FIRST): f"{FIRST} not billed (class billed on {formatdate(day(RUN_I))})."},
		)

	def test_b1_only_a_full_credit_note_takes_the_bill_back(self):
		self.classmates(3)
		cancelled, corrected = self.student(), self.student()
		enrollments = {student: self.enroll(student) for student in (cancelled, corrected)}
		for student, taken_back in ((cancelled, -1000), (corrected, -300)):
			self.bill(student, FIRST)
			second = self.bill(student, SECOND)
			self.invoice(student, days_ago=RUN_II, total=taken_back, return_against=second, is_return=1)

		self.assertEqual(
			self.by_reference("B1"),
			{
				(enrollments[cancelled], SECOND): f"{SECOND} not billed (class billed on "
				f"{formatdate(day(RUN_II))})."
			},
		)

	def test_b1_class_not_billed_yet(self):
		self.classmates(1)
		self.enroll(self.student())
		self.enroll(self.student())
		self.enroll(self.student(), program=KG)

		self.assertEqual(self.find("B1"), [])

	def test_b1_new_student_gets_no_row_before_the_waiting_days(self):
		self.classmates(2, installments=(FIRST,))
		self.classmates(2, installments=())
		for run_days_ago in (0, -5):
			with self.subTest(run_days_ago=run_days_ago):
				frappe.db.savepoint("exc_new_student")
				for student in ("_EXC-S1", "_EXC-S2", "_EXC-S3"):
					self.bill(student, SECOND, days_ago=run_days_ago)
				new = self.enroll(self.student(), days_ago=1)

				self.assertNotIn(new, {row.reference_name for row in self.find("B1")})
				self.assertEqual(
					[row.part for row in self.find("B1", days=1) if row.reference_name == new], ["none"]
				)
				frappe.db.rollback(save_point="exc_new_student")
				self.counter -= 1

	def test_b1_class_that_grows_stays_billed(self):
		self.classmates(15, installments=(FIRST,))
		missed = self.enroll(self.student())
		for _ in range(24):
			self.enroll(self.student(), days_ago=3)  # after the run

		self.assertEqual(self.by_reference("B1"), {(missed, "none"): "No installment billed this year."})

	def test_b1_class_billed_by_two_schedules(self):
		late_joiners = insert(
			"Fee Schedule",
			academic_year=YEAR,
			program=GRADE,
			fee_structure=TERM_STRUCTURE,
			custom_installment_type=FIRST,
			company=COMPANY,
			docstatus=1,
		).name
		self.classmates(3, installments=(FIRST,))
		late = self.student()
		self.enroll(late)
		self.bill(late, FIRST, days_ago=RUN_I - 30, schedule=late_joiners)
		missed = self.enroll(self.student())

		self.assertEqual(self.by_reference("B1"), {(missed, "none"): "No installment billed this year."})
		enrollments = common.get_enrollments(YEAR)
		self.assertEqual(bills.get_term_runs(YEAR, enrollments)[SCHOOL, GRADE][FIRST]["date"], day(RUN_I))

	def test_b1_bill_posted_on_the_next_run_date(self):
		self.classmates(2)
		student = self.student()
		enrollment = self.enroll(student)
		self.invoice(student, days_ago=RUN_II)

		self.assertEqual([key for key in self.by_reference("B1")], [(enrollment, FIRST)])

	def test_b1_only_the_latest_enrollment_is_checked(self):
		self.classmates(2)
		student = self.student()
		self.enroll(student)
		latest = self.enroll(student, days_ago=100)

		self.assertEqual([key for key in self.by_reference("B1")], [(latest, "none")])

	def test_b1_no_installment_billed_at_all(self):
		self.classmates(4)
		nothing, full_year, late, new = (self.student() for _ in range(4))
		first = self.enroll(nothing)
		second = self.enroll(full_year)
		self.full_year(full_year)
		third = self.enroll(late, days_ago=30)  # after both runs
		self.bill(late, FIRST, items=(TRANSPORT,))  # not a bill
		self.enroll(new, days_ago=3)

		rows = {(row.reference_name, row.part): row for row in self.find("B1")}

		self.assertEqual(
			{key: row.problem for key, row in rows.items()},
			{
				(first, "none"): "No installment billed this year.",
				(second, "none"): "No installment billed this year. There is only a Full Year invoice.",
				(third, "none"): "No installment billed this year.",
			},
		)
		self.assertEqual((rows[first, "none"].company, rows[first, "none"].academic_year), (COMPANY, YEAR))

	def test_b1_row_of_a_finished_year_stays_open(self):
		setup.sync_checks()
		student, classmate = self.student(), self.student()
		old = self.enroll(student, days_ago=450, year=OLD_YEAR)
		self.enroll(classmate, days_ago=450, year=OLD_YEAR)
		schedule = self.schedule(FIRST, year=OLD_YEAR)
		self.bill(classmate, FIRST, days_ago=400, schedule=schedule)
		saved = {"exception_check": "B1", "academic_year": OLD_YEAR, "reference_name": old}
		insert("Data Exception", row_key=f"B1|Program Enrollment|{old}|none", status="Open", **saved)
		# The new year runs as usual.
		self.classmates(1, installments=(FIRST,))
		missing = self.student()
		current = self.enroll(missing)

		register.run_check("B1")

		rows = frappe.get_all(
			"Data Exception",
			filters={"exception_check": "B1"},
			fields=["reference_name", "academic_year", "status"],
		)
		self.assertEqual(
			sorted((r.reference_name, r.academic_year, r.status) for r in rows),
			sorted([(old, OLD_YEAR, "Open"), (current, YEAR, "Open")]),
		)

	# ------------------------------------------------------------ B2

	def test_b2_installment_billed_twice(self):
		student = self.student()
		self.enroll(student)
		first = self.bill(student, FIRST, name="_EXC-INV-B", total=950)
		latest = self.invoice(student, FIRST, days_ago=RUN_I - 5, name="_EXC-INV-A", total=1000)
		self.invoice(student, FIRST, total=300)  # a small correction bill

		rows = self.find("B2")

		self.assertEqual(len(rows), 1)
		row = rows[0]
		self.assertEqual(row.problem, f"2 {FIRST} invoices of about the same amount: {latest}, {first}.")
		self.assertEqual(
			(row.reference_doctype, row.reference_name, row.part, row.key),
			("Sales Invoice", latest, FIRST, f"{student}|{YEAR}|{FIRST}"),
		)
		self.assertEqual((row.amount, row.company, row.academic_year), (950, COMPANY, YEAR))
		self.assertEqual((row.student, row.edu_branch), (student, SCHOOL))

	def test_b2_first_installment_with_the_wrong_type(self):
		self.classmates(2)
		student = self.student()
		self.enroll(student)
		late = self.invoice(student, SECOND, days_ago=RUN_II + 5, name="_EXC-INV-A")
		run = self.bill(student, SECOND, name="_EXC-INV-B")

		self.assertEqual(
			self.by_reference("B2"),
			{
				(run, SECOND): f"2 {SECOND} invoices of about the same amount: {late}, {run}. "
				f"There is no {FIRST} invoice, so one of them may be {FIRST} with the wrong type."
			},
		)

	def test_b2_double_below_a_larger_invoice(self):
		student = self.student()
		self.invoice(student, FIRST, total=2000)
		first = self.invoice(student, FIRST, total=1000, name="_EXC-INV-A")
		second = self.invoice(student, FIRST, total=950, name="_EXC-INV-B")

		self.assertEqual(
			[(row.reference_name, row.amount, row.problem) for row in self.find("B2")],
			[(second, 950, f"2 {FIRST} invoices of about the same amount: {first}, {second}.")],
		)

	def test_b2_look_alikes(self):
		top_up, small, credited, draft, free, one = (self.student() for _ in range(6))
		for student in (top_up, small, credited, draft, one):
			self.bill(student, FIRST)
		self.invoice(top_up, FIRST, items=(TRANSPORT,))  # transport with the same type
		self.invoice(small, FIRST, total=899)
		again = self.invoice(credited, FIRST)
		self.invoice(credited, total=-1000, return_against=again, is_return=1)
		self.invoice(draft, FIRST, docstatus=0)
		self.bill(free, FIRST, total=0)
		self.invoice(free, FIRST, total=0)
		self.invoice(one, SECOND)
		# A Full Year bill on the fee account is one invoice, not two.
		self.full_year(top_up, debit_to=FEES)
		# The Full Year memo bill stands beside the installment bills.
		self.full_year(one)

		self.assertEqual(self.find("B2"), [])

	def test_b2_two_full_year_invoices(self):
		student = self.student()
		# One invoice for each of the student's two enrollments.
		self.enroll(student)
		self.enroll(student, program=KG)
		first = self.full_year(student, name="_EXC-INV-A")
		second = self.full_year(student, name="_EXC-INV-B")
		cancelled = self.full_year(student)
		self.invoice(student, total=-2700, return_against=cancelled, is_return=1, debit_to=MEMO)

		rows = self.find("B2")

		self.assertEqual(
			[(r.reference_name, r.part, r.key, r.amount, r.problem) for r in rows],
			[
				(
					second,
					FY,
					f"{student}|{YEAR}|{FY}",
					2700,
					f"2 {FY} invoices of about the same amount: {first}, {second}.",
				)
			],
		)

	# ------------------------------------------------------------ B3

	def test_b3_draft_invoice(self):
		copy, lone, untyped, fresh, other_year = (self.student() for _ in range(5))
		submitted = self.bill(copy, FIRST)
		draft = self.bill(copy, FIRST, made=20, docstatus=0)
		alone = self.invoice(lone, SECOND, made=7, docstatus=0)
		self.invoice(lone, FIRST)  # another installment
		no_type = self.invoice(untyped, made=30, docstatus=0)
		credit_note = self.invoice(untyped, FIRST, total=-5, made=8, docstatus=0, is_return=1)
		self.invoice(untyped)
		self.invoice(fresh, made=6, docstatus=0)
		old_draft = self.invoice(other_year, FIRST, days_ago=300, docstatus=0)
		self.bill(other_year, FIRST)  # this year's invoice is not a copy of last year's draft

		rows = {row.reference_name: row for row in self.find("B3")}

		self.assertEqual(
			{name: row.problem for name, row in rows.items()},
			{
				draft: f"Draft since {formatdate(day(20))}. {submitted} is already submitted for {FIRST}: "
				"delete the draft if it is a copy.",
				alone: f"Draft since {formatdate(day(7))}.",
				no_type: f"Draft since {formatdate(day(30))}.",
				credit_note: f"Draft credit note since {formatdate(day(8))}.",
				old_draft: f"Draft since {formatdate(day(300))}.",
			},
		)
		row = rows[draft]
		self.assertEqual(
			(row.reference_doctype, row.student, row.company, row.amount, row.since, row.academic_year),
			("Sales Invoice", copy, COMPANY, 1000, day(20), None),
		)

	# ------------------------------------------------------------ B5

	def test_b5_type_does_not_match_the_fee_schedule(self):
		students = [self.student() for _ in range(3)]
		term = self.schedule(SECOND)
		untyped_term = insert(
			"Fee Schedule", academic_year=YEAR, fee_structure=TERM_STRUCTURE, company=COMPANY
		).name
		full_year = self.schedule(FY, FY_STRUCTURE)
		annual = self.schedule(None, ANNUAL_STRUCTURE)
		# Right.
		self.bill(students[0], SECOND)
		self.invoice(students[0], THIRD, schedule=untyped_term)
		self.full_year(students[0])
		self.invoice(students[0], schedule=annual)
		# Wrong.
		self.invoice(students[0], FIRST, schedule=term)
		self.invoice(students[1], FIRST, schedule=term, docstatus=0)
		self.invoice(students[2], schedule=term)
		self.invoice(students[1], schedule=untyped_term)
		self.invoice(students[1], SECOND, schedule=full_year, debit_to=MEMO)
		self.invoice(students[1], FIRST, schedule=annual)
		self.invoice(students[2], total=-1, schedule=term, is_return=1)

		rows = {(row.reference_name, row.part): row for row in self.find("B5")}

		self.assertEqual(
			{key: row.problem for key, row in rows.items()},
			{
				(term, FIRST): f"2 invoices have the type {FIRST}, expected {SECOND}.",
				(term, ""): f"1 invoice has the type empty, expected {SECOND}.",
				(untyped_term, ""): "1 invoice has the type empty, expected an installment.",
				(full_year, SECOND): f"1 invoice has the type {SECOND}, expected {FY}.",
				(annual, FIRST): f"1 invoice has the type {FIRST}, expected no type.",
			},
		)
		row = rows[term, FIRST]
		self.assertEqual(
			(row.reference_doctype, row.company, row.academic_year), ("Fee Schedule", COMPANY, YEAR)
		)

	def test_b5_invoice_taken_back_in_full_is_left_out(self):
		student = self.student()
		wrong = self.bill(student, FIRST, debit_to=MEMO, schedule=self.schedule(SECOND))
		self.invoice(student, total=-1000, return_against=wrong, is_return=1, debit_to=MEMO)

		self.assertEqual(self.find("B5"), [])

	def test_b5_account_of_a_manual_invoice(self):
		student = self.student()
		self.enroll(student)
		self.invoice(student, FY, debit_to=MEMO)
		self.invoice(student, FIRST)
		self.invoice(student)
		self.invoice(student, debit_to=OTHER_ACCOUNT)
		on_memo = self.invoice(student, FIRST, debit_to=MEMO, docstatus=0)
		no_type = self.invoice(student, debit_to=MEMO)
		on_fees = self.invoice(student, FY)

		rows = {(row.reference_name, row.part): row for row in self.find("B5")}

		self.assertEqual(
			{key: row.problem for key, row in rows.items()},
			{
				(on_memo, None): f"On the Full Year account, but the type is {FIRST}.",
				(no_type, None): "On the Full Year account, but the type is empty.",
				(on_fees, None): "Type Full Year, but not on the Full Year account.",
			},
		)
		row = rows[on_fees, None]
		self.assertEqual(
			(row.reference_doctype, row.student, row.edu_branch, row.company, row.academic_year),
			("Sales Invoice", student, SCHOOL, COMPANY, YEAR),
		)

	def test_b5_company_without_a_full_year_account(self):
		frappe.db.delete("Fee Structure", {"name": FY_STRUCTURE})
		self.invoice(self.student(), FY)

		self.assertEqual(self.find("B5"), [])

	# ------------------------------------------------------------ P1

	def ledger(self, student, amount, account=FEES, customer=None):
		insert(
			"Payment Ledger Entry",
			party_type="Customer",
			party=customer or self.customer(student),
			account=account,
			amount=-amount,
			against_voucher_type="Payment Entry",
			delinked=0,
		)

	def test_p1_money_not_matched(self):
		student, more, small, little_due, elsewhere, drafts, spent = (self.student() for _ in range(7))
		self.invoice(student, days_ago=40, outstanding_amount=600)
		self.invoice(student, days_ago=90, outstanding_amount=500)
		self.invoice(student, outstanding_amount=1)
		self.ledger(student, 700)
		self.invoice(more, days_ago=20, outstanding_amount=100)
		self.ledger(more, 5000)
		self.invoice(small, outstanding_amount=1000)
		self.ledger(small, 99)
		self.invoice(little_due, outstanding_amount=99)
		self.ledger(little_due, 1000)
		self.invoice(elsewhere, outstanding_amount=1000, debit_to=MEMO)
		self.ledger(elsewhere, 1000)
		self.ledger(elsewhere, 1000, account=OTHER_ACCOUNT)
		self.invoice(drafts, outstanding_amount=1000, docstatus=0)
		self.invoice(drafts, outstanding_amount=1000, is_return=1)
		self.ledger(drafts, 1000)
		self.invoice(spent, outstanding_amount=1000)

		rows = {row.reference_name: row for row in self.find("P1")}

		self.assertEqual(
			{name: (row.amount, row.problem) for name, row in rows.items()},
			{
				student: (700, "Money is on the ledger, but 2 open invoices are not matched with it."),
				more: (100, "Money is on the ledger, but 1 open invoice is not matched with it."),
			},
		)
		row = rows[student]
		self.assertEqual(
			(row.reference_doctype, row.part, row.student, row.edu_branch, row.company, row.since),
			("Student", FEES, student, SCHOOL, COMPANY, day(90)),
		)

	def test_p1_money_of_a_shared_customer_counts_once(self):
		first = self.student(customer="_EXC-FAM")
		second = self.student(customer="_EXC-FAM")
		for student in (first, second):
			self.invoice(student, outstanding_amount=500, customer="_EXC-FAM")
		self.ledger(first, 700, customer="_EXC-FAM")

		self.assertEqual(
			{row.reference_name: row.amount for row in self.find("P1")}, {first: 500, second: 200}
		)

	def credit_note(self, student, against, total, open_amount=None, **values):
		return self.invoice(
			student,
			total=-total,
			outstanding_amount=-(total if open_amount is None else open_amount),
			is_return=1,
			return_against=against,
			**values,
		)

	def test_open_credit_notes(self):
		student, paid = self.student(), self.student()
		cancelled = self.invoice(student, outstanding_amount=1000)
		self.credit_note(student, cancelled, 1000)  # only takes its own invoice back
		corrected = self.invoice(student, outstanding_amount=1000)
		self.credit_note(student, corrected, 300)
		self.credit_note(student, corrected, 40, docstatus=0)
		self.credit_note(student, None, 5, debit_to=OTHER_ACCOUNT)
		# Paid, then taken back: the family's money.
		refund = self.invoice(paid)
		self.credit_note(paid, refund, 800)

		self.assertEqual(
			common.get_open_credit_notes(),
			{(self.customer(student), FEES): 300, (self.customer(paid), FEES): 800},
		)

	def test_p1_credit_notes_reduce_what_is_due(self):
		corrected, cancelled = self.student(), self.student()
		bill = self.invoice(corrected, outstanding_amount=1000)
		self.credit_note(corrected, bill, 300)
		self.ledger(corrected, 5000)
		gone = self.invoice(cancelled, outstanding_amount=1000)
		self.credit_note(cancelled, gone, 1000)
		self.ledger(cancelled, 5000)

		self.assertEqual(
			[(row.reference_name, row.amount) for row in self.find("P1")], [(corrected, 700)]
		)

	# ------------------------------------------------------------ P2

	def payment_request(self, invoice, docstatus=1):
		insert(
			"Payment Request", reference_doctype="Sales Invoice", reference_name=invoice, docstatus=docstatus
		)

	def test_p2_invoice_without_payment_request(self):
		student, paid = self.student(), self.student()
		unsent = self.invoice(student, outstanding_amount=800, days_ago=2)
		cancelled = self.invoice(student, outstanding_amount=50, days_ago=30)
		self.payment_request(cancelled, docstatus=2)
		self.payment_request(cancelled, docstatus=0)
		sent = self.invoice(student, outstanding_amount=800)
		self.payment_request(sent)
		self.invoice(student, outstanding_amount=800, days_ago=1)
		self.invoice(student, outstanding_amount=800, made=1)
		self.invoice(student, outstanding_amount=1)
		self.invoice(student, outstanding_amount=800, docstatus=0)
		self.invoice(student, outstanding_amount=800, debit_to=MEMO)
		self.invoice(student, outstanding_amount=800, is_return=1)
		self.invoice(student, outstanding_amount=800, days_ago=300)  # last year
		# The family has paid: the money only needs matching.
		self.invoice(paid, outstanding_amount=900)
		self.ledger(paid, 900)
		part_paid = self.invoice(paid, outstanding_amount=901)

		rows = {row.reference_name: row for row in self.find("P2")}

		text = "No payment request was made for this invoice."
		self.assertEqual(
			{name: (row.amount, row.problem) for name, row in rows.items()},
			{unsent: (800, text), cancelled: (50, text), part_paid: (901, text)},
		)
		row = rows[unsent]
		self.assertEqual(
			(row.reference_doctype, row.student, row.edu_branch, row.company, row.since, row.academic_year),
			("Sales Invoice", student, SCHOOL, COMPANY, day(2), YEAR),
		)

	def test_p2_money_and_credit_notes_are_used_once(self):
		twice, corrected, cancelled = self.student(), self.student(), self.student()
		self.invoice(twice, days_ago=90, outstanding_amount=1000)
		newer = self.invoice(twice, days_ago=40, outstanding_amount=1000)
		self.ledger(twice, 1000)
		bill = self.invoice(corrected, outstanding_amount=1000)
		self.credit_note(corrected, bill, 300)
		self.ledger(corrected, 700)
		gone = self.invoice(cancelled, outstanding_amount=1000, days_ago=90)
		self.credit_note(cancelled, gone, 1000)
		other = self.invoice(cancelled, outstanding_amount=1000, days_ago=40)

		self.assertEqual({row.reference_name for row in self.find("P2")}, {newer, other})

	def test_p2_money_too_small_for_one_invoice_stays_for_the_next(self):
		student = self.student()
		large = self.invoice(student, days_ago=90, outstanding_amount=1000)
		self.invoice(student, days_ago=40, outstanding_amount=400)
		self.ledger(student, 500)

		self.assertEqual([row.reference_name for row in self.find("P2")], [large])

	# ------------------------------------------------------------ P3

	def receipt(self, student, made=10, mode="Cash", **values):
		return insert(
			"Payment Entry",
			creation=f"{day(made)} 10:00:00",
			company=COMPANY,
			paid_amount=400,
			mode_of_payment=mode,
			**{
				"payment_type": "Receive",
				"party_type": "Customer",
				"party": self.customer(student) if student else "_EXC-Nobody",
				"docstatus": 0,
				**values,
			},
		).name

	def test_p3_draft_receipt(self):
		student = self.student()
		cash = self.receipt(student, made=7)
		online = self.receipt(student, mode="Gateway")
		unknown = self.receipt(None, mode=None)
		self.receipt(student, made=6)
		self.receipt(student, docstatus=1)
		self.receipt(student, docstatus=2)
		self.receipt(student, payment_type="Pay")
		self.receipt(student, party_type="Supplier")

		rows = {row.reference_name: row for row in self.find("P3")}

		self.assertEqual(
			{name: row.problem for name, row in rows.items()},
			{
				cash: f"Draft receipt since {formatdate(day(7))}, paid by Cash.",
				online: f"Paid online on {formatdate(day(10))}, but the receipt is still a draft.",
				unknown: f"Draft receipt since {formatdate(day(10))}.",
			},
		)
		row = rows[cash]
		self.assertEqual(
			(row.reference_doctype, row.student, row.edu_branch, row.company, row.amount, row.since),
			("Payment Entry", student, SCHOOL, COMPANY, 400, day(7)),
		)
		self.assertEqual((rows[unknown].student, rows[unknown].edu_branch), (None, None))


class TestRealBills(FrappeTestCase):
	"""The checks on invoices that a fee schedule made."""

	PROGRAM = "_EXC Real Class"
	GROUP = "_EXC Real Group"
	CATEGORY = "_EXC Real Tuition"

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		ensure_production_only_fields()  # first: its DDL commits
		create_academic_year()
		create_academic_term(term_start_date="2023-04-01", term_end_date="2023-09-30")
		create_program(cls.PROGRAM)
		create_fee_category(cls.CATEGORY)
		frappe.db.set_single_value("Education Settings", "user_creation_skip", 1)
		cls.students = []
		for number in (1, 2):
			student = create_student(
				first_name="_EXC",
				last_name=f"Real {number}",
				student_email_id=f"_exc_real{number}@example.com",
			)
			cls.students.append(student.name)
			create_program_enrollment(
				student_name=student.name, program=cls.PROGRAM, enrollment_date=nowdate(), submit=1
			)
		create_student_group(student_group_name=cls.GROUP, program=cls.PROGRAM)

		cls.company = "_Test Company"
		cls.structure = frappe.get_doc(
			{
				"doctype": "Fee Structure",
				"academic_year": DEFAULT_ACADEMIC_YEAR,
				"program": cls.PROGRAM,
				"company": cls.company,
				"receivable_account": common.get_fee_accounts()[cls.company],
				"custom_installment": FIRST,
				"components": [{"fees_category": cls.CATEGORY, "amount": 1000, "total": 1000}],
			}
		).insert()
		cls.structure.submit()

	def find(self, code, days=None):
		check = registry.get_checks()[code]
		students = set(self.students)
		return [
			row
			for row in check.find(check.days if days is None else days)
			if row.student in students or row.reference_doctype == "Fee Schedule"
		]

	def setUp(self):
		frappe.db.savepoint("exc_real_test")

	def tearDown(self):
		frappe.db.rollback(save_point="exc_real_test")

	def make_schedule(self):
		schedule = get_fee_structure(self.structure.name)
		schedule.due_date = add_days(nowdate(), 2)
		schedule.custom_installment_type = FIRST
		schedule.append("student_groups", {"student_group": self.GROUP})
		schedule.save()
		schedule.submit()
		return schedule

	def make_invoice(self, schedule, student):
		invoice = frappe.get_doc("Sales Invoice", create_sales_invoice(schedule.name, student))
		if invoice.docstatus == 0:
			invoice.submit()
		return invoice

	def make_credit_note(self, invoice, rate=None):
		credit_note = make_sales_return(invoice.name)
		if rate:
			credit_note.items[0].rate = rate
		credit_note.insert()
		credit_note.submit()
		return credit_note

	def test_real_credit_notes(self):
		billed = self.students[0]
		schedule = self.make_schedule()
		taken_back, corrected = (self.make_invoice(schedule, billed) for _ in range(2))
		full = self.make_credit_note(taken_back)
		partial = self.make_credit_note(corrected, rate=300)
		# As ERPNext books them: the credit note stays open on itself, the invoice in full.
		for doc, due in ((taken_back, 1000), (full, -1000), (corrected, 1000), (partial, -300)):
			self.assertEqual(frappe.db.get_value("Sales Invoice", doc.name, "outstanding_amount"), due)
		account = (corrected.customer, corrected.debit_to)

		self.assertEqual(common.get_open_credit_notes()[account], 300)
		with patch.object(common, "get_current_year", return_value=DEFAULT_ACADEMIC_YEAR):
			self.assertEqual(
				[(row.reference_name, row.amount) for row in self.find("P2", days=0)],
				[(corrected.name, 1000)],
			)
			insert(
				"Payment Ledger Entry",
				party_type="Customer",
				party=corrected.customer,
				account=corrected.debit_to,
				amount=-5000,
				against_voucher_type="Payment Entry",
				delinked=0,
			)
			self.assertEqual(self.find("P2", days=0), [])
			self.assertEqual([row.amount for row in self.find("P1")], [700])

	def test_real_fee_schedule_invoices(self):
		billed, missed = self.students
		schedule = self.make_schedule()
		invoice = self.make_invoice(schedule, billed)
		year = DEFAULT_ACADEMIC_YEAR

		with patch.object(common, "get_current_year", return_value=year):
			# No bill at all, and joined today: nothing until the waiting days are over.
			self.assertEqual(self.find("B1"), [])
			self.assertEqual(
				[(row.student, row.part, row.problem) for row in self.find("B1", days=0)],
				[(missed, "none", "No installment billed this year.")],
			)
			self.assertEqual(self.find("B2"), [])
			self.assertEqual(self.find("B5"), [])
			self.assertEqual(
				[(row.reference_name, row.amount) for row in self.find("P2", days=0)], [(invoice.name, 1000)]
			)

			self.make_invoice(schedule, billed)
			self.assertEqual(
				[(row.student, row.part, row.amount) for row in self.find("B2")], [(billed, FIRST, 1000)]
			)

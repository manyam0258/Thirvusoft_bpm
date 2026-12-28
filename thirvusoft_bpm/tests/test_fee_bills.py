"""BILL-34, BILL-35: the bills of a whole Fee Schedule. One for each child, each saved on its own, and only what is
missing when the work is started again."""

from unittest.mock import patch

import frappe
from education.education.test_utils import (
	create_fee_category,
	create_program,
	create_program_enrollment,
	create_student_group,
)
from frappe.utils import add_days, getdate, nowdate

from thirvusoft_bpm.tests.fee_test_case import COMPANY, GROUP, PROGRAM, FeeTestCase, get_or_create
from thirvusoft_bpm.thirvusoft_bpm.custom.py import fee_schedule as schedules
from thirvusoft_bpm.thirvusoft_bpm.custom.py import student_invoices, transactions

OTHER_PROGRAM = "_BILL35 Other Class"
OTHER_GROUP = "_BILL35 Other Group"
OTHER_FEE = "_BILL35 Other Fee"
NEXT_YEAR = "_BILL35 2024-2025"


class TestFeeBills(FeeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		create_program(OTHER_PROGRAM)
		create_fee_category(OTHER_FEE)

	def setUp(self):
		super().setUp()
		patcher = patch.object(transactions.time, "sleep")
		self.sleep = patcher.start()
		self.addCleanup(patcher.stop)

	def create(self, schedule):
		"""(status, error log) of the schedule after the button."""
		schedule.reload()
		schedule.create_fees()
		return frappe.db.get_value("Fee Schedule", schedule.name, ["status", "error_log"])

	def bills(self, schedule, doctype="Sales Invoice"):
		"""[(student, bill)], so that a second bill of a child is seen."""
		rows = frappe.get_all(doctype, {"fee_schedule": schedule.name}, ["student", "name"], order_by="name")
		return [(row.student, row.name) for row in rows]

	def assertEachHasOne(self, schedule, doctype="Sales Invoice"):
		self.assertEqual(
			sorted(student for student, _bill in self.bills(schedule, doctype)), sorted(self.group_students)
		)

	def break_child(self, student, error=None, times=None):
		"""Until the test ends, or `times` often, the bill of this child fails."""
		make, left = student_invoices.get_fees_mapped_doc, [times]

		def broken(**kwargs):
			bill = make(**kwargs)
			if kwargs["student_id"] == student.name and left[0] != 0:
				left[0] = left[0] and left[0] - 1
				if error:
					raise error
				bill.customer = None
			return bill

		return patch.object(student_invoices, "get_fees_mapped_doc", broken)

	# ------------------------------------------------------------ one bill for each child

	def test_schedule_makes_an_invoice_for_each_child(self):
		schedule = self.make_schedule(posting_date=add_days(nowdate(), -3))
		self.assertEqual(self.create(schedule), ("Invoice Created", None))
		self.assertEachHasOne(schedule)
		invoice = frappe.get_doc("Sales Invoice", self.bills(schedule)[0][1])
		self.assertEqual((invoice.docstatus, invoice.custom_installment_type), (0, "Installment I"))
		self.assertEqual(invoice.items[0].cost_center, self.cost_center)

		# Again changes nothing, for example after a second click.
		first = self.bills(schedule)
		self.assertEqual(self.create(schedule), ("Invoice Created", None))
		self.assertEqual(self.bills(schedule), first)

	def test_two_enrollments_are_one_bill_with_the_class_of_the_schedule(self):
		create_program_enrollment(student_name=self.devi.name, program=OTHER_PROGRAM, submit=1)
		schedule = self.make_schedule()
		self.create(schedule)
		self.assertEachHasOne(schedule)
		invoice = frappe.get_doc("Sales Invoice", dict(self.bills(schedule))[self.devi.name])
		self.assertEqual(invoice.program, PROGRAM)
		self.assertEqual(
			frappe.db.get_value("Program Enrollment", invoice.program_enrollment, "program"), PROGRAM
		)

	def test_schedule_of_the_other_class_leaves_the_child_out(self):
		create_program_enrollment(student_name=self.devi.name, program=OTHER_PROGRAM, submit=1)
		self.create(self.make_schedule())
		gauri = self.make_other_child("Gauri")
		create_student_group(student_group_name=OTHER_GROUP, program=OTHER_PROGRAM)
		schedule = self.make_other_schedule(OTHER_PROGRAM, OTHER_GROUP)
		status, text = self.create(schedule)
		self.assertEqual(status, "Invoice Created")
		self.assertEqual([student for student, _bill in self.bills(schedule)], [gauri])
		self.assertIn("Left out", text)
		self.assertIn(self.devi.name, text)
		self.assertNotIn(gauri, text)

	def make_other_child(self, first_name):
		student = frappe.copy_doc(frappe.get_doc("Student", self.devi.name))
		student.update({"first_name": first_name, "student_email_id": f"{first_name}35@example.com"})
		student.update({"customer": None, "user": None, "guardians": []})
		student.insert()
		create_program_enrollment(student_name=student.name, program=OTHER_PROGRAM, submit=1)
		return student.name

	def make_other_schedule(self, program, group):
		"""Another fee under Installment I, as the Annual Fee is."""
		structure = frappe.copy_doc(self.term_structure)
		structure.program = program
		structure.components[0].update({"fees_category": OTHER_FEE, "item": OTHER_FEE})
		structure.insert(ignore_mandatory=True)  # on production the Annual Fee has no program
		structure.submit()
		schedule = self.make_schedule(structure)
		if group != GROUP:
			frappe.db.set_value(
				"Fee Schedule Student Group", {"parent": schedule.name}, "student_group", group
			)
			schedule.reload()
		return schedule

	def test_annual_fee_and_installment_do_not_block_each_other(self):
		annual, installment = self.make_other_schedule(None, GROUP), self.make_schedule()
		for schedule in (annual, installment):
			self.assertEqual(self.create(schedule), ("Invoice Created", None))
			self.assertEachHasOne(schedule)
		self.assertNotIn(self.devi.name, self.offered(installment))
		self.assertIn(self.devi.name, self.offered(self.make_schedule(installment="Installment II")))

	def offered(self, schedule):
		return [row["value"] for row in student_invoices.get_students(schedule.name)]

	def test_second_schedule_for_the_same_fees_is_refused(self):
		self.create(self.make_schedule())
		again = self.make_schedule()
		with self.assertRaisesRegex(frappe.ValidationError, "have this bill already"):
			self.create(again)
		self.assertEqual(self.bills(again), [])
		self.assertEqual(frappe.db.get_value("Fee Schedule", again.name, "status"), "Invoice Pending")

	def test_late_fee_from_the_schedule_is_not_the_bill(self):
		schedule = self.make_schedule()
		late_fee = student_invoices.make_bill(schedule, self.devi.name, nowdate(), schedule.due_date)
		late_fee.items[0].update({"item_code": OTHER_FEE, "item_name": OTHER_FEE})
		late_fee.save()
		self.create(schedule)
		self.assertEqual([student for student, _bill in self.bills(schedule)].count(self.devi.name), 2)

	def test_child_who_left_gets_no_bill(self):
		schedule = self.make_schedule()  # after this: a new schedule refuses groups with such a child
		enrollment = {"student": self.farid.name, "program": PROGRAM}
		frappe.db.set_value("Program Enrollment", enrollment, "custom_disabled", 1)
		self.assertEqual(self.create(schedule), ("Invoice Created", None))
		self.assertNotIn(self.farid.name, dict(self.bills(schedule)))

	def test_class_of_the_year_after_the_promotion(self):
		"""The enrollment for the next year is the latest one, but the bill is for this year."""
		get_or_create(
			"Academic Year",
			{"academic_year_name": NEXT_YEAR},
			{"year_start_date": "2024-04-01", "year_end_date": "2025-03-31"},
		)
		frappe.get_doc(
			{
				"doctype": "Program Enrollment",
				"student": self.devi.name,
				"program": OTHER_PROGRAM,
				"academic_year": NEXT_YEAR,
				"enrollment_date": "2024-04-01",
			}
		).insert().submit()
		schedule = self.make_schedule()
		self.create(schedule)
		invoice = dict(self.bills(schedule))[self.devi.name]
		self.assertEqual(frappe.db.get_value("Sales Invoice", invoice, "program"), PROGRAM)

	# ------------------------------------------------------------ settings of Education

	def test_installments_are_invoices_whatever_the_switch_says(self):
		"""BILL-34: "Create Sales Order" made orders of Installment I without a word."""
		frappe.db.set_single_value("Education Settings", "create_so", 1)
		for structure, installment, status, doctype in (
			(self.term_structure, "Installment I", "Invoice Pending", "Sales Invoice"),
			(self.full_year_structure, "Full Year", "Order Pending", "Sales Order"),
			(self.annual_structure, None, "Order Pending", "Sales Order"),
		):
			with self.subTest(installment=installment):
				schedule = self.make_schedule(structure, installment)
				self.assertEqual(schedule.status, status)
				self.create(schedule)
				self.assertEachHasOne(schedule, doctype)

	def test_dates_and_submit_as_set_in_education(self):
		date = add_days(nowdate(), -3)
		for switch, submitted, expected in ((0, 0, nowdate()), (1, 1, date)):
			with self.subTest(switch=switch):
				frappe.db.set_single_value(
					"Education Settings", "sales_invoice_posting_date_fee_schedule", switch
				)
				frappe.db.set_single_value("Education Settings", "auto_submit_sales_invoice", submitted)
				schedule = self.make_schedule(
					posting_date=date, installment=f"Installment {'I' * (switch + 1)}"
				)
				self.create(schedule)
				self.assertEachHasOne(schedule)
				for _student, name in self.bills(schedule):
					invoice = frappe.get_doc("Sales Invoice", name)
					self.assertEqual(
						(invoice.docstatus, invoice.posting_date), (submitted, getdate(expected))
					)

	# ------------------------------------------------------------ problems

	def test_problem_of_one_child_does_not_stop_the_others(self):
		schedule = self.make_schedule()
		with self.break_child(self.devi):
			status, text = self.create(schedule)
		self.assertEqual(status, "Failed")
		self.assertIn("1 of 3", text)
		self.assertIn(self.devi.name, text)
		self.assertNotIn(self.esha.name, text)
		done = self.bills(schedule)
		self.assertEqual({student for student, _bill in done}, {self.esha.name, self.farid.name})

		self.assertEqual(self.create(schedule), ("Invoice Created", None))
		self.assertEachHasOne(schedule)
		self.assertLess(set(done), set(self.bills(schedule)))

	def test_unexpected_error_is_logged_and_shown(self):
		schedule = self.make_schedule()
		with self.break_child(self.devi, KeyError("broken")):
			status, text = self.create(schedule)
		self.assertEqual(status, "Failed")
		self.assertIn("broken", text)
		self.assertTrue(frappe.db.exists("Error Log", {"reference_name": schedule.name}))
		self.assertEqual(len(self.bills(schedule)), 2)

	def test_conflict_with_other_work_is_tried_again(self):
		schedule = self.make_schedule()
		with self.break_child(self.devi, frappe.QueryDeadlockError("1020"), times=2):
			self.assertEqual(self.create(schedule), ("Invoice Created", None))
		self.assertEqual(self.sleep.call_count, 2)
		self.assertEachHasOne(schedule)

	def test_conflict_that_stays_stops_the_work(self):
		schedule = self.make_schedule()
		with self.break_child(self.esha, frappe.QueryTimeoutError("1205")):
			status, text = self.create(schedule)
		self.assertEqual(status, "Failed")
		self.assertIn("kept the database busy", text)
		self.assertNotIn(self.esha.name, dict(self.bills(schedule)))
		self.assertEqual(self.create(schedule), ("Invoice Created", None))
		self.assertEachHasOne(schedule)

	def test_interrupted_work_can_be_started_again(self):
		schedule = self.make_schedule()
		student_invoices.create_bill(schedule, self.devi.name, nowdate(), schedule.due_date)
		schedule.db_set("status", "In Process")
		schedule.onload()
		self.assertFalse(schedule.get_onload("is_creating"))
		self.assertEqual(self.create(schedule), ("Invoice Created", None))
		self.assertEachHasOne(schedule)

	def test_nothing_starts_while_the_job_is_running(self):
		schedule = self.make_schedule()
		schedule.db_set("status", "In Process")
		with patch.object(student_invoices, "is_job_enqueued", return_value=True) as is_enqueued:
			schedule.onload()
			self.assertTrue(schedule.get_onload("is_creating"))
			for start in (lambda: self.create(schedule), lambda: self.offered(schedule)):
				with self.assertRaisesRegex(frappe.ValidationError, "are being created"):
					start()
		is_enqueued.assert_called_with(f"fee_schedule::{schedule.name}")
		self.assertEqual(self.bills(schedule), [])

	def test_many_children_are_billed_in_the_background(self):
		schedule = self.make_schedule()
		with (
			patch.object(schedules, "MOST_IN_REQUEST", 2),
			patch.object(frappe, "enqueue") as enqueue,
		):
			self.assertEqual(self.create(schedule), ("In Process", None))
		self.assertTrue(schedule.get_onload("is_creating"))
		self.assertEqual(schedule.get_onload("bill_doctype"), "Sales Invoice")
		self.assertEqual(self.bills(schedule), [])
		options = enqueue.call_args.kwargs
		self.assertEqual(options["job_id"], f"fee_schedule::{schedule.name}")
		self.assertTrue(options["deduplicate"] and options["enqueue_after_commit"])

		enqueue.call_args.args[0](options["fee_schedule"])
		self.assertEachHasOne(schedule)
		self.assertEqual(frappe.db.get_value("Fee Schedule", schedule.name, "status"), "Invoice Created")

	def test_needs_the_right_to_create_the_bill(self):
		schedule = self.make_schedule()
		frappe.set_user("Guest")
		with self.assertRaises(frappe.PermissionError):
			schedule.create_fees()

	# ------------------------------------------------------------ transactions

	def record_transaction(self, student=None, error=None):
		"""create_bill as in production, with the steps on the database recorded instead of done."""
		schedule, events = self.make_schedule(), []
		get_value, find = frappe.db.get_value, student_invoices.get_billed_students

		def read(*args, **kwargs):
			if kwargs.get("for_update"):
				events.append(f"lock {args[1]}")
			return get_value(*args, **kwargs)

		def look(*args):
			events.append("look")
			return find(*args)

		def make(*args):
			events.append("make")
			if error:
				raise error
			return frappe._dict(name="NEW")

		with (
			patch.dict(frappe.flags, {"in_test": False}),
			patch.object(frappe.db, "get_value", read),
			patch.object(frappe.db, "commit", lambda: events.append("commit")),
			patch.object(frappe.db, "rollback", lambda **kwargs: events.append("rollback")),
			patch.object(student_invoices, "get_billed_students", look),
			patch.object(student_invoices, "make_bill", make),
		):
			result = student_invoices.create_bill(schedule, self.devi.name, nowdate(), nowdate())
		return events, result

	def test_each_bill_is_a_short_transaction_that_starts_with_the_lock(self):
		events, result = self.record_transaction()
		self.assertEqual(events, ["commit", f"lock {COMPANY}", "look", "make", "commit"])
		self.assertEqual(result, ("NEW", None))

	def test_a_failed_bill_is_rolled_back(self):
		events, result = self.record_transaction(error=frappe.ValidationError("no fee"))
		self.assertEqual(events, ["commit", f"lock {COMPANY}", "look", "make", "rollback"])
		self.assertEqual(result, (None, "no fee"))

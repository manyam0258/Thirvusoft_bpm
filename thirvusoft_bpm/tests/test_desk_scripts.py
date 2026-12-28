"""CLN-04: what scripts on the site did before: customer and address of an applicant, the applicant's customer for
the student, the leaving request, the retained seat, and the patch that removes the scripts from the site.

Run only on an empty test site, never on a site with production data:
    bench --site fkslive-unittest run-tests --app thirvusoft_bpm --module thirvusoft_bpm.tests.test_desk_scripts
"""

import os
from unittest.mock import patch

import frappe
from frappe.utils import getdate
from frappe.workflow.doctype.workflow_action import workflow_action

from thirvusoft_bpm.patches.v15_1 import remove_desk_scripts as scripts
from thirvusoft_bpm.tests.fee_test_case import COMPANY, PROGRAM, FeeTestCase, get_or_create
from thirvusoft_bpm.thirvusoft_bpm.custom.py.program_enrollment import get_retained_seats, stop_retained_seat

LEFT = "Transfer Certificate Request"


class TestDeskScripts(FeeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		parent = frappe.db.get_value("Customer Group", {"is_group": 1})
		for group in ("Student Applicant", "Student"):
			get_or_create("Customer Group", {"customer_group_name": group}, {"parent_customer_group": parent})

	def setUp(self):
		super().setUp()
		# The approval mail of a leaving request has a PDF, which needs a program the checks on GitHub do not have.
		mail = patch.object(workflow_action, "send_workflow_action_email", autospec=True)
		mail.start()
		self.addCleanup(mail.stop)

	# ------------------------------------------------------------ applicant and student

	def make_applicant(self, **values):
		return frappe.get_doc(
			{
				"doctype": "Student Applicant",
				"first_name": "Dsk",
				"last_name": "Child",
				"program": PROGRAM,
				"academic_year": frappe.db.get_value("Academic Year", {}),
				"student_email_id": "dsk.child@example.com",
				**values,
			}
		).insert()

	def make_student_of(self, applicant):
		return frappe.get_doc(
			{
				"doctype": "Student",
				"first_name": "Dsk",
				"last_name": "Child",
				"student_email_id": "dsk.child@example.com",
				"student_applicant": applicant.name,
			}
		).insert()

	def test_applicant_gets_a_customer_and_an_address(self):
		applicant = self.make_applicant(address_line_1="1 Test Street", city="Test City", pincode="500001")
		customer = frappe.get_doc("Customer", applicant.name)
		self.assertEqual(
			(customer.customer_name, customer.customer_group, customer.custom_student_applicant),
			("Dsk Child", "Student Applicant", applicant.name),
		)
		self.assertEqual(customer.email_id, "dsk.child@example.com")
		applicant.reload()
		self.assertEqual(
			(applicant.custom_customer, applicant.custom_customer_group), (customer.name, "Student Applicant")
		)
		link = {"link_doctype": "Customer", "link_name": customer.name, "parenttype": "Address"}
		(name,) = frappe.get_all("Dynamic Link", link, pluck="parent")
		address = frappe.get_doc("Address", name)
		self.assertEqual((address.address_line1, address.city), ("1 Test Street", "Test City"))
		applicant.save()
		self.assertEqual(frappe.db.count("Customer", {"custom_student_applicant": applicant.name}), 1)

	def test_applicant_without_a_city_is_saved_without_an_address(self):
		applicant = self.make_applicant(address_line_1="1 Test Street")
		link = {"link_doctype": "Customer", "link_name": applicant.name, "parenttype": "Address"}
		self.assertFalse(frappe.db.exists("Dynamic Link", link))

	def test_student_takes_over_the_customer_of_the_applicant(self):
		applicant = self.make_applicant()
		student = self.make_student_of(applicant)
		self.assertFalse(frappe.db.exists("Customer", applicant.name))
		self.assertEqual(frappe.db.get_value("Student", student.name, "customer"), student.name)
		self.assertEqual(
			frappe.db.get_value("Customer", student.name, ["custom_student_applicant", "customer_group"]),
			(applicant.name, "Student"),
		)
		student.reload().save()
		self.assertEqual(frappe.db.count("Customer", {"custom_student_applicant": applicant.name}), 1)

	def test_customer_with_the_id_of_the_student_is_used_and_both_stay(self):
		applicant = self.make_applicant()
		student = frappe.new_doc("Student")
		student.update({"name": "DSK - 1", "student_applicant": applicant.name})
		frappe.get_doc({"doctype": "Customer", "name": "DSK - 1", "customer_name": "Dsk Double"}).insert()
		student.run_method("before_save")
		self.assertEqual(student.customer, "DSK - 1")
		self.assertTrue(frappe.db.exists("Customer", applicant.name))

	def test_student_without_an_applicant_is_left_alone(self):
		student = frappe.get_doc("Student", self.devi.name)
		student.customer = "somebody"
		student.run_method("before_save")
		self.assertEqual(student.customer, "somebody")

	# ------------------------------------------------------------ the leaving request

	def set_leaving_accounts(self, **values):
		self.set_company(
			custom_tcr_accounts=1,
			custom_seat_retaining_policy=3,
			**{
				"custom_fees_account": self.dues,
				"custom_caution_deposit_account": self.exam_fees,
				"custom_advance_annual_fees_account": self.full_year_debtors,
				"custom_excess_fees_paid_account": self.advances,
				"custom_other_account": None,
				**values,
			},
		)

	def make_request(self, **values):
		return frappe.get_doc(
			{
				"doctype": LEFT,
				"admission_no": self.devi.name,
				"institute": COMPANY,
				"ay_figures": "2027",  # else taken from the enrollment; the years of the site are numbers
				"course_last_attended": PROGRAM,
				**values,
			}
		).insert()

	def test_dues_and_refunds_come_from_the_ledger(self):
		self.set_leaving_accounts()
		self.book(self.dues, debit=700)
		self.book(self.exam_fees, credit=300)
		# On the site a student's Customer has the student's ID; with the test students of Education it differs
		frappe.db.set_value("GL Entry", {"party": self.devi.customer}, "party", self.devi.name)
		doc = self.make_request(others=50)
		self.assertEqual((doc.fees, doc.caution_deposit, doc.others), (700, -300, 50))
		self.assertEqual(doc.net_total, 450)

		doc = frappe.get_doc(LEFT, doc.name)  # as the next request of the browser does
		doc.fees = 100  # corrected by staff
		doc.save()
		self.assertEqual((doc.fees, doc.net_total), (100, -150))

	def test_missing_account_or_school_stops(self):
		self.set_leaving_accounts(custom_fees_account=None)
		with self.assertRaisesRegex(frappe.ValidationError, "Account not set in Company"):
			self.make_request()
		with self.assertRaisesRegex(frappe.ValidationError, "missing Institute"):
			self.make_request(institute=None)
		self.set_company(custom_tcr_accounts=0)
		self.assertFalse(self.make_request().net_total)

	def test_retained_seat(self):
		self.set_leaving_accounts()
		doc = self.make_request(seat_retained=1, expected_date_of_leaving="2026-05-31")
		self.assertEqual(getdate(doc.custom_seat_retain_upto), getdate("2029-05-31"))
		doc = frappe.get_doc(LEFT, doc.name)
		doc.seat_retained = 0
		doc.save()
		self.assertIsNone(doc.custom_seat_retain_upto)

	def test_log_is_created_once(self):
		self.set_leaving_accounts()
		doc = self.make_request()
		frappe.get_doc(LEFT, doc.name).save()
		(name,) = frappe.get_all("TCR Log", {"transfer_certificate_request": doc.name}, pluck="name")
		log = frappe.get_doc("TCR Log", name)
		self.assertEqual(log.student, self.devi.name)
		self.assertEqual([row.activity_type for row in log.tcr_activity], ["TCR Request Created"])

	def test_no_enrollment_while_the_seat_is_retained(self):
		self.set_leaving_accounts()
		doc = self.make_request(seat_retained=1, expected_date_of_leaving="2026-05-31")
		enrollment = frappe.copy_doc(
			frappe.get_doc("Program Enrollment", {"student": self.devi.name, "docstatus": 1})
		)
		stop_retained_seat(enrollment)  # a request that is not submitted does not count
		doc.db_set("docstatus", 1)
		frappe.db.set_value("Program Enrollment", {"student": self.devi.name}, "docstatus", 2)
		with self.assertRaisesRegex(frappe.ValidationError, "seat is retained until"):
			enrollment.insert()

	def set_state(self, request, state):
		"""As the approval workflow leaves it. Its field is not on every site."""
		if frappe.db.has_column(LEFT, "workflow_state"):
			request.db_set({"docstatus": 1, "workflow_state": state})
			return patch.object(frappe, "get_all", frappe.get_all)
		request.db_set("docstatus", 1)
		get_all = frappe.get_all

		def with_state(doctype, *args, **kwargs):
			if doctype != LEFT:
				return get_all(doctype, *args, **kwargs)
			kwargs["fields"] = [field for field in kwargs["fields"] if field != "workflow_state"]
			return [frappe._dict(row, workflow_state=state) for row in get_all(doctype, *args, **kwargs)]

		return patch.object(frappe, "get_all", with_state)

	def test_rejected_request_does_not_stop_the_enrollment(self):
		self.set_leaving_accounts()
		request = self.make_request(seat_retained=1, expected_date_of_leaving="2026-05-31")
		with self.set_state(request, "TCR Closed"):
			self.assertEqual(get_retained_seats([self.devi.name]), {})
		with self.set_state(request, "Certificate Issued"):
			self.assertEqual(
				get_retained_seats([self.devi.name, self.esha.name]), {self.devi.name: getdate("2029-05-31")}
			)

	def test_retained_seat_does_not_stop_the_class(self):
		self.set_leaving_accounts()
		request = self.make_request(seat_retained=1, expected_date_of_leaving="2026-05-31")
		tool = frappe.get_doc(
			{
				"doctype": "Program Enrollment Tool",
				"get_students_from": "Program Enrollment",
				"program": PROGRAM,
				"academic_year": frappe.db.get_value(
					"Program Enrollment", {"student": self.devi.name}, "academic_year"
				),
			}
		)
		self.assertIn(self.devi.name, [row.student for row in tool.get_students()])
		with self.set_state(request, "Certificate Issued"):
			frappe.clear_messages()
			listed = [row.student for row in tool.get_students()]
		self.assertNotIn(self.devi.name, listed)
		self.assertIn(self.esha.name, listed)
		self.assertIn(self.devi.name, str(frappe.get_message_log()))

	# ------------------------------------------------------------ the scripts on the site

	def make_job(self, script="pass"):
		return self.make_script(
			"Server Script",
			"Payment entry automations",
			script_type="Scheduler Event",
			event_frequency="Cron",
			cron_format="* * * * *",
			script=script,
			disabled=0,
		)

	def test_patch_removes_the_scripts(self):
		server = self.make_job()
		client = self.make_script("Client Script", "student", dt="Student", script="// old", enabled=1)
		other = self.make_script("Client Script", "_dsk other", dt="Student", script="// old", enabled=1)
		known = {"Payment entry automations": scripts.get_print("pass")}
		self.assertTrue(frappe.db.exists("Scheduled Job Type", {"server_script": server}))
		with (
			patch.object(scripts, "SERVER_SCRIPTS", known),
			patch.object(scripts, "CLIENT_SCRIPTS", {"student": scripts.get_print("// old")}),
		):
			scripts.execute()
			scripts.execute()
		self.assertFalse(frappe.db.exists("Server Script", server))
		self.assertFalse(frappe.db.exists("Scheduled Job Type", {"server_script": server}))
		self.assertFalse(frappe.db.exists("Client Script", client))
		self.assertTrue(frappe.db.get_value("Client Script", other, "enabled"))
		kept = frappe.get_all(
			"Deleted Document", {"deleted_name": ["in", [server, client]]}, pluck="deleted_name"
		)
		self.assertEqual(sorted(kept), sorted([server, client]))

	def test_a_changed_script_is_switched_off_and_stays(self):
		"""Somebody has changed it on production after it was moved: the change must not get lost."""
		server = self.make_job("pass  # changed")
		client = self.make_script("Client Script", "student", dt="Student", script="// changed", enabled=1)
		with patch.object(scripts.frappe, "log_error") as log_error:
			scripts.execute()
		self.assertEqual(log_error.call_count, 2)
		self.assertTrue(frappe.db.get_value("Server Script", server, "disabled"))
		self.assertEqual(frappe.db.get_value("Scheduled Job Type", {"server_script": server}, "stopped"), 1)
		self.assertFalse(frappe.db.get_value("Client Script", client, "enabled"))

	def make_script(self, doctype, name, **values):
		frappe.delete_doc(doctype, name, force=True, ignore_missing=True)
		doc = frappe.new_doc(doctype)
		doc.update(values)
		doc.insert(set_name=name)
		return doc.name

	def test_a_deploy_brings_no_script_back(self):
		files = os.listdir(frappe.get_app_path("thirvusoft_bpm", "fixtures"))
		self.assertFalse({"server_script.json", "client_script.json"} & set(files))
		self.assertFalse(frappe.get_hooks("fixtures", app_name="thirvusoft_bpm"))
		self.assertFalse(frappe.db.exists("Server Script", {"name": ["in", list(scripts.SERVER_SCRIPTS)]}))
		self.assertFalse(frappe.db.exists("Client Script", {"name": ["in", list(scripts.CLIENT_SCRIPTS)]}))

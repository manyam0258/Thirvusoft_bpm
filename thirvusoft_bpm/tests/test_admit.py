"""ADM-01: Admit, from an approved applicant to a student in one step.

Run only on an empty test site, never on a site with production data:
    bench --site fkslive-unittest run-tests --app thirvusoft_bpm --module thirvusoft_bpm.tests.test_admit
"""

from unittest.mock import patch

import frappe
from frappe.handler import is_valid_http_method
from frappe.model.mapper import get_mapped_doc
from frappe.tests import IntegrationTestCase as FrappeTestCase
from frappe.utils import add_days, getdate, nowdate

from thirvusoft_bpm.tests.utils import ensure_production_only_fields
from thirvusoft_bpm.thirvusoft_bpm.data_exceptions import registry
from thirvusoft_bpm.thirvusoft_bpm.website_admissions import admit
from thirvusoft_bpm.thirvusoft_bpm.website_admissions.utils import fill_number

SCHOOL = "ADTA"
OTHER_SCHOOL = "ADTB"
YEAR = "2097"
PROGRAM = "ADT GRADE I"
SETTINGS = "Website Admission Settings"
CLERK = "_adt_clerk@example.com"
VISITOR = "_adt_visitor@example.com"


class TestAdmit(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		ensure_production_only_fields()
		cls.company = frappe.get_all("Company", pluck="name", limit=1)[0]
		groups = {"parent_customer_group": frappe.db.get_value("Customer Group", {"is_group": 1})}
		for doctype, name, values in (
			("Edu Branch", SCHOOL, {"edu_branch": SCHOOL}),
			("Edu Branch", OTHER_SCHOOL, {"edu_branch": OTHER_SCHOOL}),
			("Program", PROGRAM, {"program_name": PROGRAM}),
			(
				"Academic Year",
				YEAR,
				{
					"academic_year_name": YEAR,
					"year_start_date": f"{int(YEAR) - 1}-04-01",
					"year_end_date": f"{YEAR}-03-31",
				},
			),
			("Customer Group", "Student Applicant", {"customer_group_name": "Student Applicant", **groups}),
			("Customer Group", "Student", {"customer_group_name": "Student", **groups}),
		):
			if not frappe.db.exists(doctype, name):
				frappe.get_doc({"doctype": doctype, **values}).insert()
		for email, roles in ((CLERK, ["Academics User"]), (VISITOR, [])):
			if not frappe.db.exists("User", email):
				frappe.get_doc(
					{
						"doctype": "User",
						"email": email,
						"first_name": email.split("@")[0],
						"send_welcome_email": 0,
						"roles": [{"role": role} for role in roles],
					}
				).insert()

	def setUp(self):
		frappe.db.savepoint("adt_test")
		self.addCleanup(frappe.db.rollback, save_point="adt_test")
		self.addCleanup(frappe.set_user, "Administrator")
		settings = frappe.get_single(SETTINGS)
		settings.update(
			{
				"enabled": 0,
				"applicant_series": "ADT-{year}-",
				"schools": [
					{
						"edu_branch": SCHOOL,
						"company": self.company,
						"admit": 1,
						"student_email": "child{#}@school.example",
						"virtual_account": "ADTX{####}",
					},
					{"edu_branch": OTHER_SCHOOL, "company": self.company},
				],
			}
		)
		settings.save()

	def make_guardian(self, name="Test Father", **values):
		return (
			frappe.get_doc({"doctype": "Guardian", "guardian_name": name, **values})
			.insert(ignore_mandatory=True)
			.name
		)

	def make_applicant(self, status="Approved", **values):
		guardian = self.make_guardian(email_address="father.adt@example.com")
		return frappe.get_doc(
			{
				"doctype": "Student Applicant",
				"first_name": "Adt Child",
				"program": PROGRAM,
				"academic_year": YEAR,
				"date_of_birth": "2020-05-01",
				"application_status": status,
				"custom_edu_branch": SCHOOL,
				"custom_registration_no": f"{SCHOOL}-{YEAR}-1",
				"guardians": [{"guardian": guardian, "relation": "Father"}],
				"siblings": [{"full_name": "Adt Sibling"}],
				**values,
			}
		).insert()

	def make_number(self, number, school=SCHOOL, **values):
		return frappe.get_doc(
			{"doctype": "Admission", "edu_branch": school, "series_number": number, **values}
		).insert()

	def admit(self, applicant, school=SCHOOL, number=None, **changes):
		details = admit.get_details(applicant.name, school)
		values = {field["fieldname"]: field["default"] for field in details["fields"]}
		values |= {"academic_year": details["academic_year"], "joining_date": nowdate()}
		with patch.object(frappe.db, "commit", side_effect=AssertionError("Admit must not commit")):
			return admit.admit(
				applicant.name, school, number or details["number"], frappe.as_json(values | changes)
			)

	def assert_problem(self, text, applicant):
		"""The dialog names it, and the step itself refuses it too."""
		self.assertIn(text, " ".join(admit.get_details(applicant.name, SCHOOL)["problems"]))
		students = frappe.db.count("Student")
		with self.assertRaisesRegex(frappe.ValidationError, text):
			self.admit(applicant)
		self.assertEqual(frappe.db.count("Student"), students)

	# --- the whole step ---

	def test_admit(self):
		self.make_number(41)
		applicant = self.make_applicant()
		customer = frappe.db.get_value("Customer", {"custom_student_applicant": applicant.name})
		if not customer:  # the Server Script that makes it is switched off on this site
			admit.ensure_customer(applicant)
		journal = self.make_journal(applicant.name)
		result = self.admit(applicant)

		student = frappe.get_doc("Student", result["student"])
		self.assertEqual(student.name, f"{SCHOOL} - 42")
		self.assertTrue(frappe.db.exists("Admission", student.name))
		self.assertEqual(
			(student.student_applicant, student.student_email_id, student.edu_branch, student.customer),
			(applicant.name, "child42@school.example", SCHOOL, student.name),
		)
		self.assertEqual([row.guardian for row in student.guardians], [applicant.guardians[0].guardian])
		self.assertEqual([row.full_name for row in student.siblings], ["Adt Sibling"])
		guardian = frappe.get_doc("Guardian", applicant.guardians[0].guardian)
		self.assertEqual([row.student for row in guardian.ts_students], [student.name])

		# One customer: the applicant's, with its entries
		self.assertFalse(frappe.db.exists("Customer", applicant.name))
		renamed = frappe.get_doc("Customer", student.name)
		self.assertEqual((renamed.customer_group, renamed.customer_name), ("Student", "Adt Child"))
		self.assertEqual(renamed.custom_student_applicant, applicant.name)
		self.assertEqual(
			frappe.get_all("GL Entry", {"voucher_no": journal, "party_type": "Customer"}, pluck="party"),
			[student.name],
		)

		enrollment = frappe.get_doc("Program Enrollment", result["enrollment"])
		self.assertEqual(
			(enrollment.docstatus, enrollment.student, enrollment.program, enrollment.academic_year),
			(0, student.name, PROGRAM, YEAR),
		)
		self.assertEqual(enrollment.enrollment_date, getdate(nowdate()))
		applicant.reload()
		self.assertEqual(
			(applicant.application_status, applicant.custom_customer, applicant.custom_customer_group),
			("Admitted", student.name, "Student"),
		)

	def make_journal(self, customer):
		"""Money that arrived while the child was an applicant."""
		get_account = lambda **filters: frappe.db.get_value(  # noqa: E731
			"Account", {"company": self.company, "is_group": 0, "disabled": 0, **filters}
		)
		cost_center = frappe.db.get_value("Cost Center", {"company": self.company, "is_group": 0})
		receivable = {"account": get_account(account_type="Receivable"), "party_type": "Customer"}
		income = {"account": get_account(root_type="Income"), "cost_center": cost_center}
		journal = frappe.get_doc(
			{
				"doctype": "Journal Entry",
				"company": self.company,
				"posting_date": nowdate(),
				"accounts": [
					{**receivable, "party": customer, "credit_in_account_currency": 100},
					{**income, "debit_in_account_currency": 100},
				],
			}
		)
		with patch.object(frappe.db, "commit"):  # the Journal Entry hook of this app commits
			journal.insert()
			journal.submit()
		return journal.name

	def test_nothing_is_left_after_a_failure(self):
		applicant = self.make_applicant()
		admit.rename_customer(applicant, applicant.name + "-X")  # makes sure that there is one customer
		doctypes = ("Admission", "Student", "Customer", "Program Enrollment")
		before = [frappe.get_all(doctype, pluck="name", order_by="name") for doctype in doctypes]
		frappe.db.savepoint("adt_step")
		enrollment = "education.education.doctype.program_enrollment.program_enrollment.ProgramEnrollment"
		with (
			patch(f"{enrollment}.validate", side_effect=frappe.ValidationError("stop")),
			self.assertRaisesRegex(frappe.ValidationError, "stop"),
		):
			self.admit(applicant)
		frappe.db.rollback(save_point="adt_step")  # what Frappe does with a failed request
		after = [frappe.get_all(doctype, pluck="name", order_by="name") for doctype in doctypes]
		self.assertEqual(before, after)
		self.assertEqual(applicant.reload().application_status, "Approved")

	def test_applicant_typed_by_staff(self):
		applicant = self.make_applicant(custom_edu_branch=None, student_email_id="own.adt@example.com")
		result = self.admit(applicant, first_name="Adt Corrected", enabled=0, customer="Someone Else")
		student = frappe.get_doc("Student", result["student"])
		self.assertEqual((student.first_name, student.student_email_id), ("Adt Corrected", "own.adt@example.com"))
		# Only what the dialog asks for is taken over.
		self.assertEqual((student.enabled, student.customer), (1, student.name))
		applicant.reload()
		self.assertEqual((applicant.custom_edu_branch, applicant.custom_company), (SCHOOL, self.company))

	def test_enabled_where_new_students_are_not(self):
		def map_disabled(*args):
			student = get_mapped_doc(*args)
			student.enabled = 0  # production has this as the default of the field
			return student

		with patch.object(admit, "get_mapped_doc", map_disabled):
			result = self.admit(self.make_applicant())
		self.assertEqual(frappe.db.get_value("Student", result["student"], "enabled"), 1)

	def test_joining_date_in_the_future(self):
		result = self.admit(self.make_applicant(), joining_date=add_days(nowdate(), 60))
		date = getdate(add_days(nowdate(), 60))
		self.assertEqual(frappe.db.get_value("Student", result["student"], "joining_date"), date)
		enrolled_on = frappe.db.get_value("Program Enrollment", result["enrollment"], "enrollment_date")
		self.assertEqual(enrolled_on, date)

	# --- the number ---

	def test_next_number(self):
		self.assertEqual(admit.get_next_number(SCHOOL), 1)
		self.make_number(9)
		self.make_number(10)
		self.make_number(700, school=OTHER_SCHOOL)
		self.make_number(0, pre_admission=1, series="900")
		self.assertEqual(admit.get_next_number(SCHOOL), 11)
		self.assertEqual(admit.get_next_number(SCHOOL, for_update=True), 11)

	def test_number_given_to_another_child_meanwhile(self):
		applicant = self.make_applicant()
		self.make_number(1)
		with self.assertRaisesRegex(frappe.ValidationError, "Open Admit again to use 2"):
			self.admit(applicant, number=1)

	def test_someone_else_is_admitting(self):
		applicant = self.make_applicant()
		with (
			patch.object(admit, "rename_customer", side_effect=frappe.QueryDeadlockError),
			self.assertRaisesRegex(frappe.ValidationError, "Someone else is admitting"),
		):
			self.admit(applicant)

	def test_fill_number(self):
		self.assertEqual(fill_number("ABC{####}", 42), "ABC0042")
		self.assertEqual(fill_number("abc{#}@school.example", 1042), "abc1042@school.example")
		self.assertEqual(fill_number(None, 1), "")

	# --- what must be corrected first ---

	def test_not_approved(self):
		self.assert_problem("not Approved", self.make_applicant(status="Applied"))

	def test_admitted_only_once(self):
		applicant = self.make_applicant()
		self.admit(applicant)
		self.assert_problem("exists already for this applicant", applicant)

	def test_customer_with_the_number_exists(self):
		frappe.get_doc(
			{"doctype": "Customer", "name": f"{SCHOOL} - 1", "customer_name": "Adt", "customer_type": "Individual"}
		).insert(set_name=f"{SCHOOL} - 1")
		self.assert_problem(f"Customer {SCHOOL} - 1 exists already", self.make_applicant())

	def test_guardian_without_a_mandatory_field(self):
		guardian = self.make_guardian("Nomail Adt")
		applicant = self.make_applicant(guardians=[{"guardian": guardian, "relation": "Father"}])
		email = frappe.get_meta("Guardian").get_field("email_address")
		with patch.object(email, "reqd", 1):  # as in production
			self.assert_problem("Nomail Adt", applicant)

	def test_dialog_asks_for_the_mandatory_fields_of_student(self):
		applicant = self.make_applicant()
		account = frappe.get_meta("Student").get_field("virtual_account")
		with patch.object(account, "reqd", 1):  # as in production
			fields = {f["fieldname"]: f["default"] for f in admit.get_details(applicant.name, SCHOOL)["fields"]}
			self.assertEqual(fields["virtual_account"], "ADTX0001")
			result = self.admit(applicant)
		self.assertEqual(frappe.db.get_value("Student", result["student"], "virtual_account"), "ADTX0001")
		self.assertEqual(fields["first_name"], "Adt Child")
		self.assertNotIn("joining_date", fields)

	# --- who and where ---

	def test_switched_on_per_school(self):
		self.assertEqual(admit.get_schools(), [SCHOOL])
		with self.assertRaisesRegex(frappe.ValidationError, "not switched on"):
			self.admit(self.make_applicant(), school=OTHER_SCHOOL)

	def test_permissions(self):
		applicant = self.make_applicant()
		frappe.set_user(CLERK)
		self.assertEqual(admit.get_schools(), [SCHOOL])
		self.assertEqual(admit.get_details(applicant.name, SCHOOL)["number"], 1)
		frappe.set_user(VISITOR)
		self.assertEqual(admit.get_schools(), [])
		for call in (
			lambda: admit.get_details(applicant.name, SCHOOL),
			lambda: admit.admit(applicant.name, SCHOOL, 1, "{}"),
		):
			self.assertRaises(frappe.PermissionError, call)

	def test_only_post_admits(self):
		frappe.local.request = frappe._dict(method="GET")
		self.addCleanup(delattr, frappe.local, "request")
		with self.assertRaises(frappe.PermissionError):
			is_valid_http_method(admit.admit)

	def test_patterns_need_the_place_of_the_number(self):
		for field, value in (("student_email", "child@school.example"), ("virtual_account", "ADTX")):
			settings = frappe.get_single(SETTINGS)
			settings.schools[0].set(field, value)
			self.assertRaisesRegex(frappe.ValidationError, "place of the number", settings.save)
		settings = frappe.get_single(SETTINGS)
		settings.schools[0].student_email = "child{#}"
		self.assertRaises(frappe.InvalidEmailAddressError, settings.save)

	# --- the daily check ---

	def test_money_left_on_the_applicants_customer(self):
		def find():
			return [row for row in registry.get_checks()["A2"].find(0) if row.edu_branch == SCHOOL]

		applicant = self.make_applicant()
		if not admit.get_customers(applicant):
			admit.ensure_customer(applicant)
		self.make_journal(applicant.name)
		student = self.admit(applicant)["student"]
		self.assertEqual(find(), [])

		# As it happened by hand: a second customer, and the money on the first one
		frappe.rename_doc("Customer", student, applicant.name, force=True, rebuild_search=False)
		second = frappe.get_doc({"doctype": "Customer", "customer_name": "Adt", "customer_type": "Individual"})
		second.insert(set_name=student)
		frappe.db.set_value("Student", student, "customer", student)
		(found,) = find()
		self.assertEqual(
			(found.reference_name, found.student, found.company, found.amount),
			(applicant.name, student, self.company, 100),
		)

"""ADM-02: registrations from the school's website become Student Applicants, with a made-up website.

Run only on an empty test site, never on a site with production data:
    bench --site fkslive-unittest run-tests --app thirvusoft_bpm \
        --module thirvusoft_bpm.tests.test_website_admissions
"""

from unittest.mock import patch

import frappe
import requests
from frappe.handler import is_valid_http_method
from frappe.tests import IntegrationTestCase as FrappeTestCase
from frappe.utils import getdate

from thirvusoft_bpm.thirvusoft_bpm.data_exceptions import registry
from thirvusoft_bpm.thirvusoft_bpm.website_admissions import applicant, fetch, guardians, website

SCHOOL = "ADMA"
OTHER_SCHOOL = "ADMB"
YEAR = 2098
PROGRAM = "ADM PRE KG"
KEY = "test-key-" + "x" * 32
SETTINGS = "Website Admission Settings"
REGISTRATION = "Website Registration"
CLERK = "_adm_clerk@example.com"
VISITOR = "_adm_visitor@example.com"


def registration(number, school=SCHOOL, **changes):
	"""One registration as the website sends it."""
	data = {
		"submissionId": 100 + number,
		"registrationNumber": f"{school}-{YEAR}-{number:03}",
		"branch": school,
		"year": YEAR,
		"date": "2026-11-05T12:00:00.000Z",
		"dob": "2023-08-14",
		"name": f"Test  Child {number}",
		"gender": "Female",
		"grade": "Adm Pre-kg",
		"address": "1 Test Street, Test City",
		"source": "Word of mouth",
		"comments": "Looking forward",
		"answers": [{"question": "Siblings here?", "answer": "No"}],
		"paymentStatus": "paid",
		"fee": 500,
		"paidAt": "2026-11-05T20:00:00.000Z",
		"razorpayPaymentId": f"pay_test{number}",
	}
	for parent in ("fathers", "mothers"):
		data |= {
			f"{parent}Name": f"Test {parent}",
			f"{parent}EmailAddress": f"{parent}{number}@example.com",
			f"{parent}MobileNumber": "+910000000001",
			f"{parent}Occupation": "Engineer",
			f"{parent}Qualification": "BE",
		}
	return data | changes


class FakeWebsite:
	"""Answers like the website's /api/erp/registrations, two at a time."""

	def __init__(self):
		self.registrations = []
		self.calls = []
		self.status = 200
		self.answer = None
		self.error = None

	def get(self, url, params, headers, timeout, allow_redirects):
		self.calls.append(frappe._dict(url=url, headers=headers, redirects=allow_redirects, **params))
		if self.error:
			raise self.error
		found = [
			each
			for each in self.registrations
			if each["branch"] == params["branch"] and each["submissionId"] > params["after"]
		]
		answer = self.answer or {"registrations": found[:2], "more": len(found) > 2}
		return frappe._dict(status_code=self.status, json=lambda: answer)


class TestWebsiteAdmissions(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		company = frappe.get_all("Company", pluck="name", limit=1)[0]
		for doctype, name, values in (
			("Edu Branch", SCHOOL, {"edu_branch": SCHOOL}),
			("Edu Branch", OTHER_SCHOOL, {"edu_branch": OTHER_SCHOOL}),
			("Program", PROGRAM, {"program_name": PROGRAM}),
			("Program", "ADM GRADE IV", {"program_name": "ADM GRADE IV"}),
			("Gender", "Female", {"gender": "Female"}),
			(
				"Customer Group",
				"Student Applicant",
				{
					"customer_group_name": "Student Applicant",
					"parent_customer_group": frappe.db.get_value("Customer Group", {"is_group": 1}),
				},
			),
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
		cls.company = company

	def setUp(self):
		frappe.db.savepoint("adm_test")
		self.addCleanup(frappe.set_user, "Administrator")
		self.make_year()
		settings = frappe.get_single(SETTINGS)
		settings.update(
			{
				"enabled": 1,
				"website_url": "https://school.example/",
				"api_key": KEY,
				"first_year": YEAR,
				"applicant_series": "ADM-{year}-",
				"schools": [
					{"edu_branch": SCHOOL, "company": self.company, "enabled": 1},
					{"edu_branch": OTHER_SCHOOL, "company": self.company, "enabled": 0},
				],
			}
		)
		settings.save()
		self.website = FakeWebsite()
		patcher = patch.object(website.requests, "get", self.website.get)
		patcher.start()
		self.addCleanup(patcher.stop)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="adm_test")
		frappe.clear_document_cache(SETTINGS, SETTINGS)

	def make_year(self):
		if not frappe.db.exists("Academic Year", str(YEAR)):
			frappe.get_doc(
				{
					"doctype": "Academic Year",
					"academic_year_name": str(YEAR),
					"year_start_date": f"{YEAR - 1}-03-16",
					"year_end_date": f"{YEAR}-03-15",
				}
			).insert()

	def get(self, number, school=SCHOOL):
		return frappe.get_doc(REGISTRATION, f"{school}-{YEAR}-{number:03}")

	def applicant(self, number):
		return frappe.get_doc("Student Applicant", self.get(number).student_applicant)

	def switch_script(self, disabled):
		script = frappe.get_doc("Server Script", "customer creation")
		script.disabled = disabled
		script.save()

	# --- from the website to the applicant ---

	def test_registration_becomes_applicant_and_customer(self):
		self.website.registrations = [registration(1)]
		fetch.run()

		child = self.applicant(1)
		self.assertTrue(child.name.startswith(f"ADM-{YEAR}-"))
		self.assertEqual(child.first_name, "Test Child 1")
		self.assertEqual(child.application_status, "Applied")
		self.assertEqual((child.program, child.academic_year), (PROGRAM, str(YEAR)))
		self.assertEqual((child.custom_edu_branch, child.custom_company), (SCHOOL, self.company))
		self.assertEqual((child.date_of_birth, child.gender), (getdate("2023-08-14"), "Female"))
		self.assertEqual(child.address_line_1, "1 Test Street, Test City")
		self.assertFalse(child.student_email_id)  # must be unique, a parent's address is not

		self.assertEqual(
			[(row.relation, row.guardian_name, row.phone_number) for row in child.guardians],
			[("Father", "Test fathers", "+910000000001"), ("Mother", "Test mothers", "+910000000001")],
		)
		father = frappe.get_doc("Guardian", child.guardians[0].guardian)
		self.assertEqual(
			(father.email_address, father.occupation, father.education),
			("fathers1@example.com", "Engineer", "BE"),
		)

		customer = frappe.get_doc("Customer", child.name)
		self.assertEqual(customer.customer_group, "Student Applicant")
		self.assertEqual(customer.custom_student_applicant, child.name)
		self.assertEqual(child.custom_customer, customer.name)

		row = self.get(1)
		self.assertEqual(row.status, "Created")
		self.assertFalse(row.website_data)  # no second copy of the family's data
		self.assertEqual((row.fee, row.payment_id, row.heard_about_us), (500, "pay_test1", "Word of mouth"))
		self.assertEqual((row.comments, row.answers), ("Looking forward", "Siblings here?: No"))
		connections = frappe.get_meta("Student Applicant").get_dashboard_data()
		self.assertIn("Website Registration", [item for group in connections.transactions for item in group["items"]])

	def test_same_customer_with_and_without_the_server_script(self):
		fields = ("customer_name", "customer_type", "customer_group", "territory", "gender")
		customers = []
		for number, disabled in ((1, 0), (2, 1)):
			self.switch_script(disabled)
			self.website.registrations.append(registration(number, name="Same Child"))
			fetch.run()
			name = self.applicant(number).name
			self.assertEqual(frappe.db.count("Customer", {"custom_student_applicant": name}), 1)
			customers.append(frappe.db.get_value("Customer", name, fields))
		self.assertEqual(customers[0], customers[1])

	def test_second_run_goes_on_after_the_last_one(self):
		self.website.registrations = [registration(n) for n in range(1, 6)]
		fetch.run()
		self.assertEqual([call.after for call in self.website.calls], [0, 102, 104])
		self.assertEqual(frappe.db.count(REGISTRATION, {"status": "Created"}), 5)

		self.website.calls.clear()
		self.website.registrations.append(registration(6))
		fetch.run()
		self.assertEqual([call.after for call in self.website.calls], [105])
		self.assertEqual(frappe.db.count("Student Applicant", {"custom_edu_branch": SCHOOL}), 6)

	def test_applicant_typed_by_staff_is_kept(self):
		typed = frappe.get_doc(
			{
				"doctype": "Student Applicant",
				"first_name": "Typed By Staff",
				"custom_registration_no": f"{SCHOOL} - {YEAR} - 1",
				"program": PROGRAM,
				"academic_year": str(YEAR),
			}
		).insert()
		self.website.registrations = [registration(1)]
		fetch.run()
		self.assertEqual((self.get(1).status, self.get(1).student_applicant), ("Already There", typed.name))
		self.assertEqual(frappe.db.count("Student Applicant", {"academic_year": str(YEAR)}), 1)
		self.assertEqual(frappe.db.get_value("Student Applicant", typed.name, "first_name"), "Typed By Staff")

	# --- the parents ---

	def add_guardian(self, name, relation=None, **values):
		guardian = frappe.get_doc({"doctype": "Guardian", "guardian_name": name, **values})
		guardian.insert(ignore_mandatory=True)
		if relation:
			row = {"guardian": guardian.name, "relation": relation}
			frappe.get_doc(
				{
					"doctype": "Student Applicant",
					"first_name": "Older Child",
					"program": PROGRAM,
					"academic_year": str(YEAR),
					"guardians": [row],
				}
			).insert()
		return guardian.name

	def find(self, name, relation="Father", **values):
		return guardians.find_guardian({"guardian_name": name, **values}, relation)

	def test_brothers_and_sisters_share_their_parents(self):
		family = {"fathersEmailAddress": "family@example.com", "mothersEmailAddress": "family@example.com"}
		self.website.registrations = [registration(1, **family), registration(2, **family), registration(3)]
		before = frappe.db.count("Guardian")
		fetch.run()
		parents = [[row.guardian for row in self.applicant(n).guardians] for n in (1, 2, 3)]
		self.assertEqual(parents[0], parents[1])
		self.assertEqual(len(set(parents[0])), 2)
		# The third family has the same names and mobile in this test, so it is the same family too.
		self.assertEqual(parents[0], parents[2])
		self.assertEqual(frappe.db.count("Guardian"), before + 2)

	def test_known_guardian_is_linked_and_not_changed(self):
		known = self.add_guardian(
			"Mr. Test Fathers Rao", email_address="Old@Example.com", mobile_number="00000-00001", occupation="Pilot"
		)
		self.website.registrations = [registration(1)]
		fetch.run()
		self.assertEqual(self.applicant(1).guardians[0].guardian, known)
		guardian = frappe.get_doc("Guardian", known)
		self.assertEqual((guardian.email_address, guardian.occupation), ("Old@Example.com", "Pilot"))
		self.assertEqual(guardian.guardian_name, "Mr. Test Fathers Rao")

	def test_guardian_lists_students_not_applicants(self):
		self.website.registrations = [registration(1)]
		fetch.run()
		father = self.applicant(1).guardians[0].guardian
		student = frappe.get_doc(
			{
				"doctype": "Student",
				"first_name": "Older Child",
				"student_email_id": "older.adm@example.com",
				"guardians": [{"guardian": father, "relation": "Father"}],
			}
		).insert()
		student.reload()  # Education wrote the customer to it
		student.save()
		listed = [row.student for row in frappe.get_doc("Guardian", father).ts_students]
		self.assertEqual(listed, [student.name])

	def test_who_is_the_same_parent(self):
		mail = {"email_address": "shared.adm@example.com"}
		mother = self.add_guardian("Priya Admkumar", "Mother", **mail)
		self.assertEqual(self.find("priya  ADMKUMAR", "Mother", **mail), mother)
		self.assertEqual(self.find("Priya", "Mother", **mail), mother)
		self.assertIsNone(self.find("Admkumar", "Father", **mail))  # shares the mother's email
		self.assertIsNone(self.find("Ravi Admkumar", "Father", **mail))
		self.assertIsNone(self.find("Priya Admkumar", "Mother", email_address="other@example.com"))
		self.assertIsNone(self.find("Priya Admkumar", "Mother"))  # a name alone is not enough
		self.assertIsNone(self.find("...", "Mother", **mail))

		second = self.add_guardian("Ravi Admkumar", alternative_email="shared.adm@example.com")
		self.assertEqual(self.find("Ravi Admkumar", **mail), second)

	def test_parent_without_email_or_name(self):
		self.website.registrations = [
			registration(1, fathersEmailAddress="", fathersName="Nomail Parent", mothersName=None)
		]
		fetch.run()
		(father,) = self.applicant(1).guardians
		self.assertEqual((father.guardian_name, father.relation), ("Nomail Parent", "Father"))

	def test_app_does_not_ship_the_applicant_series(self):
		# Staff change it every year. What the app ships would come back at every deploy.
		path = frappe.get_app_path("thirvusoft_bpm", "thirvusoft_bpm", "custom", "student_applicant.json")
		setters = frappe.get_file_json(path)["property_setters"]
		self.assertNotIn("naming_series", [setter["field_name"] for setter in setters])

	def test_long_address(self):
		address = "Flat 12, " + "Very Long Road Name, " * 20
		self.website.registrations = [registration(1, address=address)]
		fetch.run()
		child = self.applicant(1)
		self.assertTrue(address.startswith(f"{child.address_line_1} {child.address_line_2}"))
		comments = frappe.get_all(
			"Comment", {"reference_name": child.name, "comment_type": "Comment"}, pluck="content"
		)
		self.assertTrue(any(" ".join(address.split()) in comment for comment in comments))

	def test_paid_time_is_shown_in_the_school_time_zone(self):
		with patch("frappe.utils.data.get_system_timezone", return_value="Asia/Kolkata"):
			paid = applicant.get_registered_on(registration(1))
			before_the_fee = applicant.get_registered_on(registration(1, paidAt=None))
		self.assertEqual(str(paid), "2026-11-06 01:30:00")
		self.assertEqual(str(before_the_fee), "2026-11-05 17:30:00")

	# --- what cannot become an applicant ---

	def test_problem_waits_with_its_reason_and_solves_itself(self):
		frappe.delete_doc("Academic Year", str(YEAR))
		self.website.registrations = [registration(1)]
		fetch.run()
		row = self.get(1)
		self.assertEqual(row.status, "Needs Attention")
		self.assertEqual(row.message, f"Academic Year {YEAR} does not exist. Create it first.")

		found = registry.get_checks()["A1"].find(0)
		self.assertEqual([(each.reference_name, each.problem) for each in found], [(row.name, row.message)])

		self.make_year()
		fetch.run()
		self.assertEqual(self.get(1).status, "Created")
		self.assertFalse(self.get(1).message)
		self.assertEqual(registry.get_checks()["A1"].find(0), [])

	def test_one_problem_does_not_stop_the_others(self):
		self.website.registrations = [registration(1, grade="Grade 99"), registration(2)]
		fetch.run()
		self.assertEqual(self.get(1).message, "No Program matches the website's grade Grade 99.")
		self.assertEqual(self.get(2).status, "Created")
		self.assertIn("1 applicants created", frappe.db.get_single_value(SETTINGS, "last_fetch_result"))

	def test_incomplete_registration_does_not_block_the_next_ones(self):
		nothing = dict.fromkeys(("date", "paidAt", "dob", "gender", "address", "fathersName", "answers"))
		self.website.registrations = [
			registration(1, **nothing),
			registration(2, **nothing, name=None),
			registration(3, **nothing, grade=None),
			registration(4),
		]
		fetch.run()
		self.assertFalse(self.applicant(1).date_of_birth)
		self.assertFalse(self.get(1).registered_on)
		self.assertEqual(self.get(2).child_name, f"{SCHOOL}-{YEAR}-002")
		self.assertEqual(self.get(2).message, "The registration has no child's name.")
		self.assertEqual(self.get(3).status, "Needs Attention")
		self.assertEqual(self.get(4).status, "Created")

	def test_all_or_nothing(self):
		self.website.registrations = [registration(1)]
		logs = {"reference_doctype": REGISTRATION}
		before = frappe.db.count("Error Log", logs)  # this table is not undone between tests
		with patch.object(applicant, "add_address", side_effect=RuntimeError("private detail")):
			fetch.run()
			fetch.run()
		row = self.get(1)
		self.assertEqual((row.status, row.message), ("Needs Attention", "Unexpected error. See the Error Log."))
		self.assertFalse(frappe.db.exists("Student Applicant", {"custom_edu_branch": SCHOOL}))
		self.assertFalse(frappe.db.exists("Guardian", {"email_address": "fathers1@example.com"}))
		self.assertFalse(frappe.db.exists("Customer", {"custom_student_applicant": ["like", "ADM-%"]}))
		self.assertEqual(frappe.db.count("Error Log", logs), before + 1)  # not at every run

	def test_try_again(self):
		self.website.registrations = [registration(1, grade="Adm Grade 5")]
		fetch.run()
		frappe.get_doc({"doctype": "Program", "program_name": "ADM GRADE V"}).insert()
		frappe.set_user(CLERK)
		self.assertEqual(fetch.try_again(f"{SCHOOL}-{YEAR}-001"), "Created")
		self.assertEqual(fetch.try_again(f"{SCHOOL}-{YEAR}-001"), "Created")
		self.assertEqual(frappe.db.count("Student Applicant", {"custom_edu_branch": SCHOOL}), 1)

	def test_grade_names(self):
		self.assertEqual(applicant.find_program("ADM - Pre - KG"), PROGRAM)
		self.assertEqual(applicant.find_program("Adm Grade 4"), "ADM GRADE IV")
		for grade in ("Adm Grade 14", "Not Qualified", "", None):
			self.assertRaises(frappe.ValidationError, applicant.find_program, grade)

	# --- the connection ---

	def test_request(self):
		fetch.run()
		(call,) = self.website.calls  # only the school that is switched on
		self.assertEqual(call.url, "https://school.example/api/erp/registrations")
		self.assertEqual((call.branch, call.from_year), (SCHOOL, YEAR))
		self.assertEqual(call.headers, {"Authorization": f"Bearer {KEY}"})
		self.assertFalse(call.redirects)

	def test_switched_off(self):
		frappe.db.set_single_value(SETTINGS, "enabled", 0)
		fetch.run()
		self.assertEqual(self.website.calls, [])
		self.assertRaises(frappe.ValidationError, fetch.fetch_now)

	def test_failed_fetch_is_reported_and_the_waiting_ones_go_on(self):
		self.website.registrations = [registration(1)]
		with patch.object(fetch, "create_applicant", return_value="New"):
			fetch.run()
		self.website.error = requests.ConnectionError(f"Bearer {KEY}")
		with self.assertRaises(website.WebsiteError) as caught:
			fetch.run()
		self.assertNotIn(KEY, str(caught.exception))
		result = frappe.db.get_single_value(SETTINGS, "last_fetch_result")
		self.assertTrue(result.startswith("The website could not be reached."))
		self.assertEqual(self.get(1).status, "Created")

		self.website.error = None
		self.website.status = 401
		with self.assertRaisesRegex(website.WebsiteError, "refused the API key"):
			fetch.run()

	def test_unexpected_answers_store_nothing(self):
		good = registration(1)
		for wrong in (
			[],
			{"registrations": None, "more": False},
			{"registrations": [], "more": True},
			{"registrations": [good | {"registrationNumber": f"{OTHER_SCHOOL}-{YEAR}-001"}], "more": False},
			{"registrations": [good | {"registrationNumber": "1"}], "more": False},
			{"registrations": [good | {"submissionId": "101"}], "more": False},
			{"registrations": [good, good], "more": False},
		):
			self.website.answer = wrong or {"error": "x"}
			with self.assertRaisesRegex(website.WebsiteError, "not as expected"):
				fetch.run()
		self.assertEqual(frappe.db.count(REGISTRATION), 0)

	# --- settings and access ---

	def save_settings(self, school=None, **changes):
		settings = frappe.get_single(SETTINGS)
		settings.update(changes)
		if school:
			settings.append("schools", {"edu_branch": school, "company": self.company, "enabled": 1})
		settings.save()

	def test_settings(self):
		self.assertEqual(frappe.db.get_single_value(SETTINGS, "website_url"), "https://school.example")
		for changes in (
			{"website_url": "http://school.example"},  # the key would travel unprotected
			{"website_url": "school.example"},
			{"website_url": "https://user:pw@school.example"},
			{"website_url": "ftp://school.example"},
			{"website_url": ""},
			{"applicant_series": "ADM-"},
			{"first_year": 0},
			{"school": SCHOOL},  # twice
			{"schools": []},
		):
			with self.subTest(changes), self.assertRaises(frappe.ValidationError):
				self.save_settings(**changes)
		self.save_settings(website_url="http://localhost:3000")
		self.save_settings(enabled=0, website_url="", first_year=0, schools=[])

	def test_open_form_does_not_bring_back_the_last_result(self):
		settings = frappe.get_single(SETTINGS)
		fetch.run()
		result = frappe.db.get_single_value(SETTINGS, "last_fetch_result")
		settings.last_fetch_result = "old"
		settings.save()
		self.assertTrue(result)
		self.assertEqual(frappe.db.get_single_value(SETTINGS, "last_fetch_result"), result)

	def test_access(self):
		self.website.registrations = [registration(1, grade="Unknown")]
		fetch.run()
		name = f"{SCHOOL}-{YEAR}-001"
		for method in (fetch.fetch_now, fetch.try_again):
			with patch.object(frappe.local, "request", frappe._dict(method="GET"), create=True):
				self.assertRaises(frappe.PermissionError, is_valid_http_method, method)
		frappe.set_user(VISITOR)
		self.assertRaises(frappe.PermissionError, fetch.fetch_now)
		self.assertRaises(frappe.PermissionError, fetch.try_again, name)
		frappe.set_user(CLERK)
		self.assertFalse(frappe.has_permission(SETTINGS, "read"))
		self.assertFalse(frappe.has_permission(REGISTRATION, "delete"))
		with patch.object(frappe, "enqueue") as enqueue:
			fetch.fetch_now()
		self.assertEqual(enqueue.call_args.kwargs["user"], CLERK)

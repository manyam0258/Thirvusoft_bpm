"""RPT-01: the enrollment and Transfer Certificate checks. Records are written with db_insert(): old,
submitted states are slow to build with real documents, and the checks only read.

Run only on an empty test site, never on a site with production data:
    bench --site fkslive-unittest run-tests --app thirvusoft_bpm \
        --module thirvusoft_bpm.tests.test_data_exceptions_enrollment
"""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase as FrappeTestCase
from frappe.utils import add_days, formatdate, getdate, now_datetime, nowdate

from thirvusoft_bpm.thirvusoft_bpm.data_exceptions import common, register, registry

YEAR = "_EXC Year Now"
OLD_YEAR = "_EXC Year Old"  # overlaps YEAR by some days
NEXT_YEAR = "_EXC Year Next"  # not started
SCHOOL = "_EXCA"
OTHER_SCHOOL = "_EXCB"
GRADE = "_EXC Grade II"
KG = "_EXC LKG"
COMPANY = "_EXC Company A"
OTHER_COMPANY = "_EXC Company B"
FEES = "_EXC Fees A"  # Company.custom_fees_account
RECEIVABLE = "_EXC Receivable B"  # no fees account: the default receivable account
OTHER_ACCOUNT = "_EXC Other"
CODES = ["E1", "E2", "E3", "E4", "E6", "T1", "T2"]


def day(days_ago):
	return getdate(add_days(nowdate(), -days_ago))


def insert(doctype, name=None, **values):
	doc = frappe.get_doc(
		{"doctype": doctype, "creation": now_datetime(), "modified": now_datetime(), **values}
	)
	doc.name = name or f"_EXC-{frappe.generate_hash(length=10)}"
	doc.db_insert()
	return doc


class TestEnrollmentAndExitChecks(FrappeTestCase):
	def setUp(self):
		frappe.db.savepoint("exc_enr_test")
		self.counter = 0
		for name, start, end in (
			(OLD_YEAR, 500, 190),
			(YEAR, 200, -165),
			(NEXT_YEAR, -100, -465),
		):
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
		insert(
			"Company",
			OTHER_COMPANY,
			company_name=OTHER_COMPANY,
			abbr="_EXCB",
			default_receivable_account=RECEIVABLE,
		)

	def tearDown(self):
		frappe.db.rollback(save_point="exc_enr_test")

	# ------------------------------------------------------------ helpers

	def student(self, school=SCHOOL, enabled=1):
		self.counter += 1
		name = f"_EXC-S{self.counter}"
		insert(
			"Student",
			name,
			first_name=name,
			student_name=f"_EXC Student {self.counter}",
			student_email_id=f"_exc{self.counter}@example.com",
			customer=f"_EXC-C{self.counter}",
			edu_branch=school,
			enabled=enabled,
		)
		return name

	def enroll(
		self, student, band="2", program=GRADE, days_ago=100, date_days_ago=None, year=YEAR, time="10:00:00",
		**values,
	):
		return insert(
			"Program Enrollment",
			student=student,
			program=program,
			academic_year=year,
			enrollment_date=day(days_ago if date_days_ago is None else date_days_ago),
			creation=f"{day(days_ago)} {time}",
			trip_band=band,
			**{"docstatus": 1, **values},
		).name

	def group(self, name, students, year=YEAR, inactive=(), based_on="Activity", **values):
		insert(
			"Student Group",
			name,
			student_group_name=name,
			academic_year=year,
			group_based_on=based_on,
			**values,
		)
		for idx, student in enumerate([*students, *inactive], 1):
			insert(
				"Student Group Student",
				parent=name,
				parenttype="Student Group",
				parentfield="students",
				idx=idx,
				student=student,
				active=0 if student in inactive else 1,
			)
		return name

	def request(self, student, days_ago=10, time="10:00:00", **values):
		return insert(
			"Transfer Certificate Request",
			admission_no=student,
			creation=f"{day(days_ago)} {time}",
			**values,
		).name

	def invoice(self, student, amount, company=COMPANY, account=FEES, docstatus=1, customer=None):
		insert(
			"Sales Invoice",
			student=student,
			customer=customer or student.replace("-S", "-C"),
			company=company,
			debit_to=account,
			outstanding_amount=amount,
			docstatus=docstatus,
		)

	def ledger(self, student, amount, account=FEES, against="Payment Entry", delinked=0):
		insert(
			"Payment Ledger Entry",
			party_type="Customer",
			party=student.replace("-S", "-C"),
			account=account,
			amount=amount,
			against_voucher_type=against,
			delinked=delinked,
		)

	def find(self, code, days=None):
		check = registry.get_checks()[code]
		return check.find(check.days if days is None else days)

	def problems(self, code, days=None):
		return {row.reference_name: row.problem for row in self.find(code, days)}

	# ------------------------------------------------------------ common

	def test_current_year_is_the_latest_started_one(self):
		self.assertEqual(common.get_current_year(), YEAR)

	def test_no_started_year_fails(self):
		frappe.db.delete("Academic Year", {"year_start_date": ["<=", nowdate()]})
		message = "No Academic Year has started. Set the start and end dates of the Academic Years."
		for code in CODES[:5]:
			with self.subTest(code=code):
				self.assertRaisesRegex(frappe.ValidationError, message, self.find, code)
		frappe.clear_messages()

	def test_transfer_certificate_checks_need_no_academic_year(self):
		student = self.student()
		name = self.request(student, days_ago=40, docstatus=0)
		certificate = self.request(self.student(), docstatus=1)
		self.invoice("_EXC-S2", 100)
		frappe.db.delete("Academic Year")

		self.assertEqual([(row.reference_name, row.academic_year) for row in self.find("T1")], [(name, None)])
		self.assertEqual(
			[(row.reference_name, row.academic_year) for row in self.find("T2")], [(certificate, None)]
		)

	def test_enrollments_of_the_year(self):
		kept = self.student()
		name = self.enroll(kept, days_ago=50, date_days_ago=80)
		late_entry = self.enroll(self.student(), days_ago=60, date_days_ago=20)
		self.enroll(self.student(), custom_disabled=1)
		self.enroll(self.student(enabled=0))
		self.enroll(self.student(), docstatus=0)
		self.enroll(self.student(), docstatus=2)
		self.enroll(self.student(), year=OLD_YEAR)

		rows = {row.name: row for row in common.get_enrollments(YEAR)}

		self.assertEqual(set(rows), {name, late_entry})
		self.assertEqual((rows[name].student, rows[name].edu_branch), (kept, SCHOOL))
		self.assertEqual((rows[name].made, rows[name].joined), (day(50), day(80)))
		self.assertEqual(rows[late_entry].joined, day(60))

	def test_band_groups_and_members(self):
		student, other = self.student(), self.student()
		self.group("_EXC old-TB2", [student], inactive=[other])
		self.group("_EXC old-TB3-1", [student])
		self.group("_EXC late1-TB4", [])
		self.group("_EXC transport", [student], based_on="Transport", custom_transport_band="5")
		self.group("_EXC late joiners", [], based_on="Transport", custom_transport_band="6",
			custom_enrolled_from=day(30))  # fmt: skip
		self.group("_EXC no band", [student])
		self.group("_EXC-TB7", [student])
		self.group("_EXC disabled-TB1", [student], disabled=1)
		self.group("_EXC last year-TB1", [student], year=OLD_YEAR)

		self.assertEqual(
			common.get_band_groups(YEAR),
			{
				"_EXC old-TB2": "2",
				"_EXC old-TB3-1": "3",
				"_EXC late1-TB4": "4",
				"_EXC transport": "5",
				"_EXC late joiners": "6",
			},
		)
		self.assertEqual(
			common.get_band_members(YEAR),
			{student: {"_EXC old-TB2": "2", "_EXC old-TB3-1": "3", "_EXC transport": "5"}},
		)

	def test_no_groups_and_no_enrollments(self):
		self.assertEqual(common.get_band_groups(YEAR), {})
		self.assertEqual(common.get_band_members(YEAR), {})
		self.assertEqual(common.get_leaving_students([]), {})
		for code in CODES:
			with self.subTest(code=code):
				self.assertEqual(self.find(code), [])

	def test_leaving_students(self):
		leaving, future, came_back, cancelled, same_day, twice = (self.student() for _ in range(6))
		for student in (leaving, future, came_back, cancelled, same_day):
			self.enroll(student, days_ago=100)
		self.enroll(twice, days_ago=100)
		self.enroll(twice, days_ago=5, program=KG)  # enrolled again after the request
		self.request(leaving, days_ago=20)
		latest = self.request(leaving, days_ago=10, expected_date_of_leaving=day(0), docstatus=1)
		self.request(leaving, days_ago=5, expected_date_of_leaving=day(-30))
		self.request(future, expected_date_of_leaving=day(-1))
		self.request(came_back, days_ago=101)
		self.request(cancelled, docstatus=2)
		self.request(same_day, days_ago=100)
		self.request(twice, days_ago=10)

		found = common.get_leaving_students(common.get_enrollments(YEAR))

		self.assertEqual(set(found), {leaving, same_day})
		self.assertEqual((found[leaving].name, found[leaving].date), (latest, day(10)))

	def test_fee_accounts_and_unmatched_credit(self):
		self.assertEqual(
			{c: a for c, a in common.get_fee_accounts().items() if c.startswith("_EXC")},
			{COMPANY: FEES, OTHER_COMPANY: RECEIVABLE},
		)
		student, small, other = self.student(), self.student(), self.student()
		self.ledger(student, -300)
		self.ledger(student, -200, against="Journal Entry")
		self.ledger(student, 100)  # partly refunded
		self.ledger(student, -50, against="Sales Invoice")  # matched
		self.ledger(student, -60, delinked=1)
		self.ledger(student, -70, account=OTHER_ACCOUNT)
		self.ledger(small, -1)
		self.ledger(other, 500)

		self.assertEqual(common.get_unmatched_credit(), {("_EXC-C1", FEES): 400})

	# ------------------------------------------------------------ E1

	def test_e1_student_in_no_band_group(self):
		member, missing, no_group, disabled_group, inactive, leaving, blank = (
			self.student() for _ in range(7)
		)
		self.enroll(member)
		missing_name = self.enroll(missing, days_ago=40, date_days_ago=90)
		no_group_name = self.enroll(no_group, band="3")
		disabled_name = self.enroll(disabled_group, band="4")
		inactive_name = self.enroll(inactive)
		self.enroll(leaving)
		self.request(leaving)
		blank_name = self.enroll(blank, band="")
		self.enroll(self.student(), custom_disabled=1)
		self.enroll(self.student(enabled=0))
		late = self.student()
		self.enroll(late)
		tb0 = self.student()
		self.enroll(tb0, band="")
		self.group("_EXC II-TB2", [member], inactive=[inactive])
		self.transport_group("_EXC II transport", [member])
		self.group("_EXC II1-TB2", [late])
		self.group("_EXC II-TB0", [tb0])
		self.group("_EXC II-TB4", [member], disabled=1)

		rows = {row.reference_name: row for row in self.find("E1")}

		start = f"Enrolled in {GRADE}, band "
		add = "but in no band group. Add the student to "
		self.assertEqual(
			{name: row.problem for name, row in rows.items()},
			{
				missing_name: f"{start}2, {add}_EXC II transport or _EXC II-TB2 or _EXC II1-TB2.",
				inactive_name: f"{start}2, {add}_EXC II transport or _EXC II-TB2 or _EXC II1-TB2.",
				no_group_name: f"{start}3, but in no band group. No group for band 3 exists yet.",
				disabled_name: f"{start}4, but in no band group. No group for band 4 exists yet.",
				blank_name: f"{start}0, {add}_EXC II-TB0.",
			},
		)
		row = rows[missing_name]
		self.assertEqual(
			(row.reference_doctype, row.student, row.edu_branch, row.since, row.academic_year),
			("Program Enrollment", missing, SCHOOL, day(90), YEAR),
		)

	def test_e1_groups_of_another_school_or_program_are_not_offered(self):
		here, there, kg, missing = (
			self.student(),
			self.student(OTHER_SCHOOL),
			self.student(),
			self.student(),
		)
		self.enroll(here, band="3")
		self.enroll(there)
		self.enroll(kg, program=KG)
		name = self.enroll(missing)
		self.group("_EXC here-TB3", [here])
		# Most members decide the school and program of a group.
		self.group("_EXC there-TB2", [there])
		self.group("_EXC kg-TB2", [kg])

		self.assertEqual(
			self.problems("E1"),
			{name: f"Enrolled in {GRADE}, band 2, but in no band group. No group for band 2 exists yet."},
		)

	def test_e1_one_row_for_a_program_without_band_groups(self):
		first, second, leaving = (self.student() for _ in range(3))
		self.enroll(first, days_ago=30)
		self.enroll(second, days_ago=70)
		self.enroll(leaving, days_ago=90)
		self.request(leaving)
		self.enroll(self.student(school=None), program=KG)

		rows = {(row.reference_name, row.part): row for row in self.find("E1")}

		self.assertEqual(set(rows), {(GRADE, SCHOOL), (KG, None)})
		row = rows[GRADE, SCHOOL]
		self.assertEqual(row.problem, f"2 students enrolled in {GRADE}, but no band group exists yet.")
		self.assertEqual(
			(row.reference_doctype, row.student, row.edu_branch, row.since, row.academic_year),
			("Program", None, SCHOOL, day(70), YEAR),
		)

	def test_e1_one_student_in_a_program_without_band_groups(self):
		self.enroll(self.student())

		self.assertEqual(
			self.problems("E1"), {GRADE: f"1 student enrolled in {GRADE}, but no band group exists yet."}
		)

	def transport_group(self, name, students=(), band="2", school=SCHOOL, program=GRADE):
		return self.group(
			name,
			list(students),
			based_on="Transport",
			custom_transport_band=band,
			custom_edu_branch=school,
			program=program,
		)

	def test_e1_names_an_empty_transport_group(self):
		member, missing, only_empty = self.student(), self.student(), self.student()
		self.enroll(member, band="3")
		name = self.enroll(missing)
		kg_name = self.enroll(only_empty, program=KG)
		self.group("_EXC II-TB3", [member])
		self.transport_group("_EXC empty II")
		# A program whose only band group is still empty has a group: rows per student.
		self.transport_group("_EXC empty KG", program=KG, band="4")
		self.transport_group("_EXC other school", school=OTHER_SCHOOL)

		start = "Enrolled in {0}, band 2, but in no band group. "
		self.assertEqual(
			self.problems("E1"),
			{
				name: start.format(GRADE) + "Add the student to _EXC empty II.",
				kg_name: start.format(KG) + "No group for band 2 exists yet.",
			},
		)

	def test_e1_transport_group_is_of_the_class_written_on_it(self):
		there, missing = self.student(OTHER_SCHOOL), self.student()
		self.enroll(there)
		name = self.enroll(missing)
		self.transport_group("_EXC II transport", [there])  # its only member is of another school

		self.assertIn("Add the student to _EXC II transport.", self.problems("E1")[name])

	def test_e1_students_with_two_enrollments_do_not_class_a_group(self):
		member, twice_a, twice_b, missing = (self.student() for _ in range(4))
		self.enroll(member)
		for student in (twice_a, twice_b):
			self.enroll(student, program=KG)
			self.enroll(student, program=KG, time="11:00:00")
		name = self.enroll(missing)
		self.group("_EXC II-TB2", [member, twice_a, twice_b])

		self.assertIn("Add the student to _EXC II-TB2.", self.problems("E1")[name])

	# ------------------------------------------------------------ E2

	def test_e2_group_band_differs_from_enrollment(self):
		wrong, right, blank_ok, blank_wrong, twice = (self.student() for _ in range(5))
		wrong_name = self.enroll(wrong, days_ago=60)
		self.enroll(right)
		self.enroll(blank_ok, band=None)
		blank_name = self.enroll(blank_wrong, band="")
		self.enroll(twice)
		self.enroll(twice, program=KG)
		self.group("_EXC II-TB2", [right])
		self.group("_EXC II-TB3", [wrong, twice, blank_wrong])
		self.group("_EXC II-TB4-1", [wrong])
		self.group("_EXC II-TB0", [blank_ok])
		self.group("_EXC II-TB5", [right], disabled=1)
		self.group("_EXC II-TB6", [], inactive=[right])
		self.group("_EXC II annual", [right])

		rows = {row.reference_name: row for row in self.find("E2")}

		self.assertEqual(
			{name: row.problem for name, row in rows.items()},
			{
				wrong_name: "Band 2 on the enrollment, but active in _EXC II-TB3, _EXC II-TB4-1.",
				blank_name: "Band 0 on the enrollment, but active in _EXC II-TB3.",
			},
		)
		row = rows[wrong_name]
		self.assertEqual(
			(row.reference_doctype, row.student, row.edu_branch, row.since, row.academic_year),
			("Program Enrollment", wrong, SCHOOL, day(60), YEAR),
		)

	# ------------------------------------------------------------ E3

	def test_e3_left_but_enrollment_active(self):
		grouped, plain, came_back, future, disabled = (self.student() for _ in range(5))
		grouped_name = self.enroll(grouped)
		plain_name = self.enroll(plain)
		self.enroll(came_back)
		self.enroll(future)
		self.enroll(disabled, custom_disabled=1)
		self.group("_EXC II-TB2", [grouped])
		self.group("_EXC II-TB3", [], inactive=[plain])
		self.request(grouped, transfer_certificate_request_date=day(12))
		self.request(plain, days_ago=8)
		self.request(came_back, days_ago=200)
		self.request(future, expected_date_of_leaving=day(-20))
		self.request(disabled)

		rows = {row.reference_name: row for row in self.find("E3")}

		left = "Transfer Certificate requested on {0}, but the enrollment is not disabled."
		self.assertEqual(
			{name: row.problem for name, row in rows.items()},
			{
				grouped_name: left.format(formatdate(day(12))) + " Still active in _EXC II-TB2.",
				plain_name: left.format(formatdate(day(8))),
			},
		)
		row = rows[grouped_name]
		self.assertEqual(
			(row.reference_doctype, row.student, row.edu_branch, row.since, row.academic_year),
			("Program Enrollment", grouped, SCHOOL, day(12), YEAR),
		)

	def test_e3_with_two_enrollments(self):
		left, came_back = self.student(), self.student()
		first = self.enroll(left, days_ago=100)
		second = self.enroll(left, days_ago=50, program=KG)
		self.enroll(came_back, days_ago=100)
		self.enroll(came_back, days_ago=5, program=KG)
		self.request(left, days_ago=20)
		self.request(came_back, days_ago=20)

		self.assertEqual(set(self.problems("E3")), {first, second})

	def test_enrolled_on_the_day_of_the_request(self):
		before, after = self.student(), self.student()
		before_name = self.enroll(before, days_ago=40, time="09:00:00")
		self.enroll(after, days_ago=40, time="11:00:00")
		before_request = self.request(before, days_ago=40)
		after_request = self.request(after, days_ago=40)

		self.assertEqual(set(self.problems("E3")), {before_name})
		problems = self.problems("T1")
		self.assertNotIn("enrolled again", problems[before_request])
		self.assertIn(f"The student enrolled again on {formatdate(day(40))}", problems[after_request])

		for name in (before_request, after_request):
			frappe.db.set_value("Transfer Certificate Request", name, "docstatus", 1)
		self.invoice(before, 100)
		self.invoice(after, 100)
		self.assertEqual(set(self.problems("T2")), {before_request})

	# ------------------------------------------------------------ E4

	def test_e4_transport_band_missing_or_wrong(self):
		empty = self.enroll(self.student(), band=None)
		zero_route = self.enroll(self.student(), band="0", route_no="7")
		zero_drop_route = self.enroll(self.student(), band="0", drop_route="9")
		empty_pickup = self.enroll(self.student(), band="", pickup_location="_EXC Stop")
		zero_drop = self.enroll(self.student(), band="0", drop_location="_EXC Stop")
		self.enroll(self.student(), band="0")
		self.enroll(self.student(), band="2", route_no="7")
		self.enroll(self.student(), band=None, custom_disabled=1)

		no_route = "Transport band is {0}, but a pickup or drop is filled in."
		self.assertEqual(
			self.problems("E4"),
			{
				empty: "Transport band is empty (0 = no transport).",
				zero_route: "Transport band is 0, but bus route 7 is filled in.",
				zero_drop_route: "Transport band is 0, but bus route 9 is filled in.",
				empty_pickup: no_route.format("empty"),
				zero_drop: no_route.format("0"),
			},
		)
		row = self.find("E4")[0]
		self.assertEqual(
			(row.reference_doctype, row.edu_branch, row.since, row.academic_year),
			("Program Enrollment", SCHOOL, day(100), YEAR),
		)
		self.assertTrue(row.student)

	# ------------------------------------------------------------ E6

	def test_e6_enrolled_twice(self):
		twice, once = self.student(), self.student()
		second = self.enroll(twice, program=KG, days_ago=20)
		first = self.enroll(twice, days_ago=90)
		self.enroll(once)
		self.enroll(once, custom_disabled=1, program=KG)
		self.enroll(once, year=OLD_YEAR)

		(row,) = self.find("E6")

		self.assertEqual(
			row.problem, f"Enrolled twice this year: {GRADE} ({first}) and {KG} ({second})."
		)
		self.assertEqual(
			(row.reference_doctype, row.reference_name, row.student, row.edu_branch, row.since,
			row.academic_year),
			("Program Enrollment", first, twice, SCHOOL, day(90), YEAR),
		)  # fmt: skip

	# ------------------------------------------------------------ T1

	def test_t1_request_waiting(self):
		waiting, by_date, again, young, closed, submitted = (self.student() for _ in range(6))
		first = self.request(waiting, days_ago=30, workflow_state="Awaiting VP Review")
		# The typed request date counts, not the day the record was made.
		second = self.request(by_date, days_ago=2, transfer_certificate_request_date=day(45))
		third = self.request(again, days_ago=60)
		self.enroll(again, days_ago=15)
		self.enroll(waiting, days_ago=100)
		self.enroll(by_date, days_ago=1, custom_disabled=1)
		self.request(young, days_ago=29)
		self.request(closed, days_ago=60, tcr_status="Closed")
		self.request(submitted, days_ago=60, docstatus=1)
		self.request(submitted, days_ago=60, docstatus=2)

		rows = {row.reference_name: row for row in self.find("T1")}

		self.assertEqual(
			{name: row.problem for name, row in rows.items()},
			{
				first: f"Awaiting VP Review since the request of {formatdate(day(30))}.",
				second: f"Draft since the request of {formatdate(day(45))}.",
				third: f"Draft since the request of {formatdate(day(60))}. The student enrolled again on "
				f"{formatdate(day(15))}: cancel this request.",
			},
		)
		row = rows[second]
		self.assertEqual(
			(row.reference_doctype, row.student, row.edu_branch, row.since, row.academic_year),
			("Transfer Certificate Request", by_date, SCHOOL, day(45), None),
		)
		self.assertEqual(set(self.problems("T1", days=45)), {second, third})

	def test_t1_without_a_workflow_state_field(self):
		name = self.request(self.student(school=None), days_ago=40)

		with patch.object(frappe.db, "has_column", return_value=False):
			self.assertEqual(
				self.problems("T1"), {name: f"Draft since the request of {formatdate(day(40))}."}
			)

	# ------------------------------------------------------------ T2

	def test_t2_left_with_fees_due(self):
		due, covered, closed, back, open_request, small = (self.student() for _ in range(6))
		for student in (due, covered, back, small):
			self.invoice(student, 1000 if student != small else 1)
		self.request(due, days_ago=50, docstatus=1)
		latest = self.request(due, days_ago=40, docstatus=1)
		self.request(due, days_ago=20)  # a newer draft is not the certificate
		self.invoice(due, -100)  # credit note
		self.invoice(due, 700, docstatus=0)
		self.invoice(due, 800, docstatus=2)
		self.invoice(due, 900, account=OTHER_ACCOUNT)
		self.invoice(due, 250, company=OTHER_COMPANY, account=RECEIVABLE)
		self.ledger(due, -300)

		self.request(covered, docstatus=1)
		self.ledger(covered, -1000)
		closed_request = self.request(closed, days_ago=30, tcr_status="Closed")
		self.invoice(closed, 500)
		self.request(back, days_ago=60, docstatus=1)
		self.enroll(back, days_ago=30)
		self.request(open_request)
		self.invoice(open_request, 1000)
		self.request(small, docstatus=1)

		rows = {(row.reference_name, row.company): row for row in self.find("T2")}

		self.assertEqual(
			{key: row.amount for key, row in rows.items()},
			{
				(latest, COMPANY): 600,
				(latest, OTHER_COMPANY): 250,
				(closed_request, COMPANY): 500,
			},
		)
		row = rows[latest, COMPANY]
		self.assertEqual(row.problem, "Left, but fees are still due.")
		self.assertEqual(
			(row.reference_doctype, row.part, row.student, row.edu_branch, row.since, row.academic_year),
			("Transfer Certificate Request", COMPANY, due, SCHOOL, day(40), None),
		)

	def test_t2_enrollment_before_the_request_or_not_active_does_not_clear(self):
		student = self.student()
		self.enroll(student, days_ago=100)
		self.enroll(student, days_ago=5, custom_disabled=1)
		self.enroll(student, days_ago=4, docstatus=0)
		name = self.request(student, docstatus=1)
		self.invoice(student, 100)

		self.assertEqual(set(self.problems("T2")), {name})

	def test_t2_acceptance_survives_a_second_finished_request(self):
		student = self.student()
		first = self.request(student, days_ago=40, docstatus=1)
		self.invoice(student, 500)
		register.run_checks(["T2"])
		(row,) = frappe.get_all("Data Exception", filters={"exception_check": "T2"}, pluck="name")
		register.accept(row, "_EXC agreed")

		second = self.request(student, days_ago=5, tcr_status="Closed")
		register.run_checks(["T2"])

		self.assertEqual(
			frappe.get_all(
				"Data Exception",
				filters={"exception_check": "T2"},
				fields=["name", "status", "reference_name"],
			),
			[{"name": row, "status": "Accepted", "reference_name": second}],
		)
		self.assertNotEqual(first, second)

	def test_t2_credit_is_used_once(self):
		first, second = self.student(), self.student()
		shared = "_EXC-SHARED"
		for student in (first, second):
			frappe.db.set_value("Student", student, "customer", shared)
		first_request = self.request(first, docstatus=1)
		second_request = self.request(second, docstatus=1)
		self.invoice(second, 500, customer=shared)
		self.invoice(first, 300, customer=shared)
		insert(
			"Payment Ledger Entry",
			party_type="Customer",
			party=shared,
			account=FEES,
			amount=-400,
			against_voucher_type="Payment Entry",
		)

		# The first student uses 300 of the 400, the second the rest.
		self.assertEqual(
			[(row.reference_name, row.amount) for row in self.find("T2")], [(second_request, 400)]
		)
		self.assertNotIn(first_request, self.problems("T2"))

	def test_t2_invoice_customer_differs_from_the_students(self):
		student = self.student()
		name = self.request(student, docstatus=1)
		self.invoice(student, 500, customer="_EXC-OTHER")
		for party, amount in (("_EXC-OTHER", -200), ("_EXC-C1", -100)):
			insert(
				"Payment Ledger Entry",
				party_type="Customer",
				party=party,
				account=FEES,
				amount=amount,
				against_voucher_type="Payment Entry",
			)

		self.assertEqual([(row.reference_name, row.amount) for row in self.find("T2")], [(name, 200)])

	# ------------------------------------------------------------ through the register

	def test_all_checks_run_and_save_their_rows(self):
		member, wrong, left, twice = (self.student() for _ in range(4))
		self.enroll(member)
		wrong_name = self.enroll(wrong, band="3")
		left_name = self.enroll(left)
		first = self.enroll(twice, days_ago=90, band="")
		self.enroll(twice, days_ago=80, program=KG)
		self.group("_EXC II-TB2", [member, wrong, left, twice])
		request = self.request(left, days_ago=40, docstatus=0)
		gone = self.student()
		certificate = self.request(gone, days_ago=50, docstatus=1)
		self.invoice(gone, 100)
		missing_name = self.enroll(self.student())

		results = register.run_checks(CODES)

		self.assertEqual(sorted(results), CODES)
		self.assertNotIn(None, results.values())
		rows = frappe.get_all(
			"Data Exception",
			filters={"exception_check": ["in", CODES]},
			fields=["exception_check", "reference_name", "amount", "status", "area", "severity"],
		)
		self.assertEqual(
			sorted((row.exception_check, row.reference_name) for row in rows),
			sorted(
				[
					("E1", missing_name),
					("E2", wrong_name),
					("E3", left_name),
					("E4", first),
					("E6", first),
					("T1", request),
					("T2", certificate),
				]
			),
		)
		by_code = {row.exception_check: row for row in rows}
		self.assertEqual(by_code["T2"].amount, 100)
		self.assertEqual({row.status for row in rows}, {"Open"})
		self.assertEqual(
			{code: (row.area, row.severity) for code, row in by_code.items()},
			{
				"E1": ("Enrollment", "High"),
				"E2": ("Enrollment", "High"),
				"E3": ("Enrollment", "Medium"),
				"E4": ("Enrollment", "Medium"),
				"E6": ("Enrollment", "Medium"),
				"T1": ("Transfer Certificate", "Medium"),
				"T2": ("Transfer Certificate", "High"),
			},
		)
		checks = registry.get_checks()
		self.assertEqual(
			{code: (checks[code].days, checks[code].roles) for code in CODES},
			{
				**{code: (0, ("Academics User", "Education Manager")) for code in CODES[:5]},
				"T1": (30, ("Academics User", "Education Manager")),
				"T2": (0, ("Accounts User", "Accounts Manager")),
			},
		)

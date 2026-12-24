"""ENR-01 (disabled enrollment), ENR-02 (Transport tab) and BILL-25 (Transport student groups).

Run only on an empty test site, never on a site with production data:
    bench --site fkslive-unittest run-tests --app thirvusoft_bpm --module thirvusoft_bpm.tests.test_enrollment_transport
"""

import frappe
from education.education.test_utils import create_academic_year
from frappe.tests import IntegrationTestCase as FrappeTestCase

from thirvusoft_bpm.patches.v15_1.program_enrollment_transport_tab import place_fields
from thirvusoft_bpm.thirvusoft_bpm.custom.py import bill_run, student_group
from thirvusoft_bpm.thirvusoft_bpm.custom.py.program_enrollment import TRANSPORT_LAYOUT

YEAR = "2023-2024"  # Education's test academic year (2023-04-01 .. 2024-03-31)
NEXT_YEAR = "_ENR 2024-2025"
BRANCH = "_ENRA"
OTHER_BRANCH = "_ENRB"
GRADE = "_ENR GRADE II"  # abbreviation "II": groups named by program
KG = "_ENR LOWER KG"  # abbreviation "LKG": groups named by abbreviation

# Production's field order (fkslive-ref, Property Setter of 2025-03-04).
PRODUCTION_ORDER = [
	"workflow_state", "student", "student_name", "enrollment_date", "column_break_4", "program",
	"academic_year", "academic_term", "image", "section_break_vsaj", "student_category",
	"student_batch_name", "column_break_ebuo", "school_house", "boarding_student", "enrolled_courses",
	"courses", "fees_tab", "section_break_7", "fees", "amended_from", "connections_tab", "drop_route",
	"drop_location", "route_no", "pickup_location", "trip_band", "trip_distance",
]  # fmt: skip


def get_or_create(doctype, name, values):
	if not frappe.db.exists(doctype, name):
		frappe.get_doc({"doctype": doctype, **values}).insert()
	return name


class TestEnrollmentTransport(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		create_academic_year()
		get_or_create(
			"Academic Year",
			NEXT_YEAR,
			{"academic_year_name": NEXT_YEAR, "year_start_date": "2024-04-01", "year_end_date": "2025-03-31"},
		)
		for branch in (BRANCH, OTHER_BRANCH):
			get_or_create("Edu Branch", branch, {"edu_branch": branch})
		get_or_create("Program", GRADE, {"program_name": GRADE, "program_abbreviation": "II"})
		get_or_create("Program", KG, {"program_name": KG, "program_abbreviation": "LKG"})
		# No portal user (and no welcome email) for test students.
		frappe.db.set_single_value("Education Settings", "user_creation_skip", 1)
		cls.counter = 0

	def setUp(self):
		frappe.db.savepoint("enr_test")

	def tearDown(self):
		frappe.db.rollback(save_point="enr_test")

	# ------------------------------------------------------------ helpers

	def student(self, branch=BRANCH, enabled=1):
		TestEnrollmentTransport.counter += 1
		doc = frappe.get_doc(
			{
				"doctype": "Student",
				"first_name": f"Enr{self.counter}",
				"student_email_id": f"enr{self.counter}_{frappe.generate_hash(length=6)}@example.com",
				"edu_branch": branch,
			}
		).insert()
		if not enabled:
			doc.db_set("enabled", 0)
		return doc.name

	def enroll(self, student, band="2", program=GRADE, year=YEAR, date="2023-04-01", submit=True):
		doc = frappe.get_doc(
			{
				"doctype": "Program Enrollment",
				"student": student,
				"program": program,
				"academic_year": year,
				"enrollment_date": date if year == YEAR else "2024-04-01",
				"trip_band": band,
			}
		).insert()
		if submit:
			doc.submit()
		return doc

	def set_disabled(self, enrollment, disabled=1):
		doc = frappe.get_doc("Program Enrollment", enrollment.name)
		doc.custom_disabled = disabled
		doc.save()
		return doc

	def group(self, name, students, program=GRADE, year=YEAR, based_on="Activity"):
		return frappe.get_doc(
			{
				"doctype": "Student Group",
				"student_group_name": name,
				"group_based_on": based_on,
				"academic_year": year,
				"program": program,
				"students": [{"student": s, "active": 1} for s in students],
			}
		).insert()

	def transport_group(self, band="2", program=GRADE, branch=BRANCH, **values):
		return frappe.get_doc(
			{
				"doctype": "Student Group",
				"student_group_name": f"_ENR T {program} {branch} {band} {frappe.generate_hash(length=4)}",
				"group_based_on": "Transport",
				"academic_year": YEAR,
				"program": program,
				"custom_edu_branch": branch,
				"custom_transport_band": band,
				**values,
			}
		).insert()

	@staticmethod
	def active(group_name):
		return set(
			frappe.get_all(
				"Student Group Student", filters={"parent": group_name, "active": 1}, pluck="student"
			)
		)

	# ------------------------------------------------------------ ENR-02: layout

	def test_transport_tab_layout_on_fresh_site(self):
		fieldnames = [df.fieldname for df in frappe.get_meta("Program Enrollment").fields]
		start = fieldnames.index("custom_transport_tab")
		self.assertEqual(fieldnames[start : start + len(TRANSPORT_LAYOUT)], list(TRANSPORT_LAYOUT))
		self.assertEqual(fieldnames[start - 1], "courses")
		self.assertEqual(fieldnames[start + len(TRANSPORT_LAYOUT)], "fees_tab")
		self.assertEqual(fieldnames[fieldnames.index("academic_term") + 1], "custom_disabled")

	def test_patch_moves_production_field_order(self):
		order = place_fields(PRODUCTION_ORDER)
		self.assertEqual(order[order.index("academic_term") + 1], "custom_disabled")
		start = order.index("courses") + 1
		self.assertEqual(order[start : start + len(TRANSPORT_LAYOUT)], list(TRANSPORT_LAYOUT))
		self.assertEqual(order[start + len(TRANSPORT_LAYOUT)], "fees_tab")
		self.assertEqual(order[-1], "connections_tab")
		self.assertEqual(sorted(order), sorted({*PRODUCTION_ORDER, "custom_disabled", *TRANSPORT_LAYOUT}))
		self.assertEqual(place_fields(order), order)  # idempotent

	# ------------------------------------------------------------ ENR-01: disabled enrollment

	def test_disabling_sets_student_inactive_in_the_years_groups(self):
		leaver, stayer = self.student(), self.student()
		enrollment = self.enroll(leaver)
		self.enroll(stayer)
		self.enroll(leaver, year=NEXT_YEAR)
		band_group = self.group("_ENR band", [leaver, stayer])
		annual_group = self.group("_ENR annual", [leaver], program=None)
		next_year_group = self.group("_ENR next", [leaver], year=NEXT_YEAR)

		self.set_disabled(enrollment)

		self.assertEqual(self.active(band_group.name), {stayer})
		self.assertEqual(self.active(annual_group.name), set())  # no other enabled enrollment that year
		self.assertEqual(self.active(next_year_group.name), {leaver})  # other year untouched

	def test_other_enabled_enrollment_keeps_program_less_groups(self):
		student = self.student()
		grade = self.enroll(student)
		self.enroll(student, program=KG)
		grade_group = self.group("_ENR grade", [student])
		annual_group = self.group("_ENR annual2", [student], program=None)

		self.set_disabled(grade)

		self.assertEqual(self.active(grade_group.name), set())
		self.assertEqual(self.active(annual_group.name), {student})

	def test_group_refuses_active_student_who_left(self):
		student = self.student()
		enrollment = self.enroll(student)
		group = self.group("_ENR refuse", [student])
		self.set_disabled(enrollment)

		group.reload()
		group.students[0].active = 1
		self.assertRaises(frappe.ValidationError, group.save)

		group.reload()
		group.students[0].active = 1
		group.disabled = 1  # a disabled group may keep them
		group.save()

	def test_bill_run_refuses_group_with_active_student_who_left(self):
		student = self.student()
		enrollment = self.enroll(student)
		group = self.group("_ENR run", [student])
		self.set_disabled(enrollment)
		frappe.db.set_value("Student Group Student", {"parent": group.name}, "active", 1)  # by hand

		schedule = frappe.get_doc(
			{
				"doctype": "Fee Schedule",
				"academic_year": YEAR,
				"program": GRADE,
				"student_groups": [{"student_group": group.name}],
			}
		)
		self.assertRaises(frappe.ValidationError, bill_run.check_exited_students, schedule)

		frappe.db.set_value("Student Group Student", {"parent": group.name}, "active", 0)
		bill_run.check_exited_students(schedule)

	def test_enrollment_tool_skips_students_who_left_and_cancelled_enrollments(self):
		staying, leaving, cancelled, amended = (self.student() for _ in range(4))
		for student in (staying, leaving):
			self.enroll(student)
		self.set_disabled(frappe.get_doc("Program Enrollment", {"student": leaving}))
		self.enroll(cancelled).cancel()
		first = self.enroll(amended)
		first.cancel()
		second = frappe.copy_doc(first)
		second.amended_from = first.name
		second.docstatus = 0  # copy_doc keeps it under tests
		second.insert().submit()

		tool = frappe.get_doc(
			{
				"doctype": "Program Enrollment Tool",
				"get_students_from": "Program Enrollment",
				"program": GRADE,
				"academic_year": YEAR,
			}
		)
		listed = [row.student for row in tool.get_students()]
		self.assertIn(staying, listed)
		self.assertNotIn(leaving, listed)
		self.assertNotIn(cancelled, listed)
		self.assertEqual(listed.count(amended), 1)

	# ------------------------------------------------------------ BILL-25: Transport groups

	def test_new_transport_group_takes_matching_enrollments(self):
		match = self.student()
		late = self.student()
		self.enroll(match, band="2")
		self.enroll(late, band="2", date="2023-06-01")
		self.enroll(self.student(), band="3")  # other band
		self.enroll(self.student(OTHER_BRANCH), band="2")  # other school
		self.enroll(self.student(), band="2", program=KG)  # other program
		self.enroll(self.student(), band="2", submit=False)  # draft
		self.enroll(self.student(), band="2").cancel()  # cancelled
		self.set_disabled(self.enroll(self.student(), band="2"))  # left
		self.enroll(self.student(enabled=0), band="2")  # disabled Student

		self.assertEqual(self.active(self.transport_group().name), {match, late})
		late_joiners = self.transport_group(custom_enrolled_from="2023-05-01")
		self.assertEqual(self.active(late_joiners.name), {late})

	def test_band_zero_takes_enrollments_without_band(self):
		no_band, zero = self.student(), self.student()
		self.enroll(no_band, band=None)
		self.enroll(zero, band="0")
		self.assertEqual(self.active(self.transport_group(band="0").name), {no_band, zero})

	def test_transport_group_needs_school_and_band(self):
		doc = frappe.get_doc(
			{
				"doctype": "Student Group",
				"student_group_name": "_ENR incomplete",
				"group_based_on": "Transport",
				"academic_year": YEAR,
				"program": GRADE,
			}
		)
		self.assertRaises(frappe.ValidationError, doc.insert)

	def test_update_students_follows_enrollment_changes(self):
		mover, leaver, newcomer = self.student(), self.student(), self.student()
		mover_enrollment = self.enroll(mover)
		leaver_enrollment = self.enroll(leaver)
		group = self.transport_group()
		self.assertEqual(self.active(group.name), {mover, leaver})

		mover_enrollment.reload()
		mover_enrollment.trip_band = "3"
		mover_enrollment.save()
		self.set_disabled(leaver_enrollment)  # already set inactive by the enrollment
		self.enroll(newcomer)

		result = student_group.update_transport_group(group.name)
		self.assertEqual((result["added"], result["removed"], result["students"]), (1, 1, 1))
		self.assertEqual((result["added_students"], result["removed_students"]), ([newcomer], [mover]))
		self.assertEqual(self.active(group.name), {newcomer})

		self.set_disabled(leaver_enrollment, 0)  # back again
		self.assertEqual(student_group.update_transport_group(group.name)["added"], 1)
		self.assertEqual(self.active(group.name), {newcomer, leaver})
		self.assertFalse(student_group.update_transport_group(group.name)["changed"])

	def test_group_names_follow_the_school_convention(self):
		self.assertEqual(student_group.make_group_name("PPG", "2027", GRADE, "2"), f"PPG-2027-{GRADE}-TB2")
		self.assertEqual(student_group.make_group_name("NSG", "2027", KG, "0", "1"), "NSG-2027-LKG1-TB0")

	def test_create_transport_groups_preview_then_create_then_update(self):
		a, b, kg = self.student(), self.student(), self.student()
		self.enroll(a, band="1")
		self.enroll(b, band="2")
		self.enroll(kg, band="1", program=KG)
		self.enroll(self.student(OTHER_BRANCH), band="1")
		args = {"edu_branch": BRANCH, "academic_year": YEAR, "bands": ["1", "2"]}

		preview = student_group.create_transport_groups(**args, preview=1)
		names = {f"{BRANCH}-{YEAR}-{GRADE}-TB1", f"{BRANCH}-{YEAR}-{GRADE}-TB2", f"{BRANCH}-{YEAR}-LKG-TB1"}
		self.assertEqual({row["group"] for row in preview}, names)
		self.assertTrue(all(row["action"] == "Create" and row["students"] == 1 for row in preview))
		self.assertFalse(any(frappe.db.exists("Student Group", name) for name in names))

		created = student_group.create_transport_groups(**args, preview=0)
		self.assertEqual({row["action"] for row in created}, {"Create"})
		self.assertEqual(self.active(f"{BRANCH}-{YEAR}-{GRADE}-TB1"), {a})
		self.assertEqual(self.active(f"{BRANCH}-{YEAR}-LKG-TB1"), {kg})

		again = student_group.create_transport_groups(**args, preview=0)
		self.assertEqual({row["action"] for row in again}, {"No change"})

		newcomer = self.student()
		self.enroll(newcomer, band="2")
		updated = student_group.create_transport_groups(**args, programs=[GRADE], preview=0)
		tb2 = next(row for row in updated if row["group"].endswith("TB2"))
		self.assertEqual((tb2["action"], tb2["added"]), ("Update", 1))
		self.assertEqual(self.active(f"{BRANCH}-{YEAR}-{GRADE}-TB2"), {b, newcomer})

	def test_form_proposes_a_free_name(self):
		usual = f"{BRANCH}-{YEAR}-{GRADE}-TB4"
		proposed = student_group.get_transport_group_name(BRANCH, YEAR, GRADE, "4")
		self.assertEqual((proposed["name"], proposed["taken_name"]), (usual, None))

		self.group(usual, [])
		proposed = student_group.get_transport_group_name(BRANCH, YEAR, GRADE, "4")
		self.assertEqual(
			(proposed["name"], proposed["taken_name"], proposed["taken_by"]), (f"{usual}-1", usual, "Activity")
		)
		self.group(f"{usual}-1", [])
		self.assertEqual(
			student_group.get_transport_group_name(BRANCH, YEAR, GRADE, "4")["name"], f"{usual}-2"
		)

	def test_create_transport_groups_never_touches_a_group_with_the_same_name(self):
		student = self.student()
		self.enroll(student, band="4")
		usual = f"{BRANCH}-{YEAR}-{GRADE}-TB4"
		self.group(usual, [])
		args = {"edu_branch": BRANCH, "academic_year": YEAR, "bands": ["4"]}

		[row] = student_group.create_transport_groups(**args, preview=1)
		self.assertEqual((row["action"], row["group"]), ("Create", f"{usual}-1"))
		self.assertIn(f"{usual} already exists (Activity)", row["note"])

		[row] = student_group.create_transport_groups(**args, preview=0)  # usual name, not a chosen one
		self.assertEqual(row["action"], "Skip")
		self.assertEqual(self.active(usual), set())

	def test_create_transport_groups_saves_the_chosen_rows_under_the_chosen_names(self):
		a, b, c = self.student(), self.student(), self.student()
		self.enroll(a, band="1")
		self.enroll(b, band="2")
		self.enroll(c, band="3")
		args = {"edu_branch": BRANCH, "academic_year": YEAR, "preview": 0}
		result = student_group.create_transport_groups(
			**args,
			groups=frappe.as_json(
				[
					{"program": GRADE, "band": "1", "group": " _ENR own name "},
					{"program": GRADE, "band": "2", "group": "_ENR own name"},  # same name twice
				]
			),
		)
		self.assertEqual([row["action"] for row in result], ["Create", "Skip"])
		self.assertEqual(self.active("_ENR own name"), {a})
		self.assertEqual(frappe.db.count("Student Group", {"custom_edu_branch": BRANCH}), 1)

		# the group is found again by its filters, whatever its name
		newcomer = self.student()
		self.enroll(newcomer, band="1")
		[row] = student_group.create_transport_groups(
			**args, groups=[{"program": GRADE, "band": "1", "group": "_ENR other name"}]
		)
		self.assertEqual((row["action"], row["group"]), ("Update", "_ENR own name"))
		self.assertEqual(self.active("_ENR own name"), {a, newcomer})

	def test_late_joiner_groups_need_a_name_suffix(self):
		self.enroll(self.student(), band="5", date="2023-06-01")
		self.enroll(self.student(), band="5")
		args = {"edu_branch": BRANCH, "academic_year": YEAR, "bands": ["5"], "enrolled_from": "2023-05-01"}
		self.assertRaises(frappe.ValidationError, student_group.create_transport_groups, **args)

		result = student_group.create_transport_groups(**args, name_suffix="1", preview=0)
		self.assertEqual([(row["group"], row["students"]) for row in result], [(f"{BRANCH}-{YEAR}-{GRADE}1-TB5", 1)])

	def test_preview_warns_about_students_active_in_another_group(self):
		student = self.student()
		self.enroll(student, band="6")
		self.group("_ENR old band group", [student])
		[row] = student_group.create_transport_groups(BRANCH, YEAR, bands=["6"], preview=1)
		self.assertEqual(row["action"], "Create")
		self.assertTrue(row["overlap"])
		self.assertIn("_ENR old band group (1)", row["note"])

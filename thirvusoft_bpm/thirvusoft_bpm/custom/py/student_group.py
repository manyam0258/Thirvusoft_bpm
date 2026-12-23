"""Student Group customisations.

BILL-25: "Transport" groups for the bill run. A Transport group holds the students of one school (Student
› Edu Branch), program, academic year and transport band (Program Enrollment › Trip Band), optionally only
those enrolled on or after a date (late joiners). Students come from submitted enrollments that are not
disabled; "Update Students from Enrollments" and the "Create Transport Groups" list action bring the groups
in line with the enrollments (new students, exits, band changes) before each bill run.

ENR-01: no group keeps a student active whose enrollment is disabled (student left).
"""

import frappe
from frappe import _
from frappe.utils import getdate

from thirvusoft_bpm.thirvusoft_bpm.custom.py.program_enrollment import get_exited_students

TRANSPORT = "Transport"
BANDS = ("0", "1", "2", "3", "4", "5", "6")


# ------------------------------------------------------------------ doc events


def before_validate(doc, method=None):
	"""doc_events: Student Group.before_validate. A new Transport group fills itself from the enrollments."""
	if doc.group_based_on == TRANSPORT and doc.is_new() and not doc.students and has_transport_filters(doc):
		sync_students(doc)


def validate(doc, method=None):
	"""doc_events: Student Group.validate."""
	if doc.group_based_on == TRANSPORT:
		missing = [
			label
			for label, value in (
				(_("Program"), doc.program),
				(_("Edu Branch"), doc.custom_edu_branch),
				(_("Transport Band"), doc.custom_transport_band),
			)
			if not value
		]
		if missing:
			frappe.throw(_("A Transport group needs {0}.").format(", ".join(missing)))
	validate_exited_students(doc)


def validate_exited_students(doc):
	"""ENR-01: refuse active students whose enrollment of the group's year (and program) is disabled."""
	if doc.disabled:
		return
	active = [row for row in doc.students if row.active]
	exited = get_exited_students([row.student for row in active], doc.academic_year, doc.program)
	if exited:
		names = ", ".join(f"{row.student} ({row.student_name})" for row in active if row.student in exited)
		frappe.throw(
			_("These students left (enrollment for {0} disabled). Untick Active or remove them: {1}").format(
				doc.academic_year, names
			),
			title=_("Students who left"),
		)


# ------------------------------------------------------------------ students of a Transport group


def has_transport_filters(doc):
	return bool(doc.academic_year and doc.program and doc.custom_edu_branch and doc.custom_transport_band)


def get_transport_students(
	academic_year, program, edu_branch, band, academic_term=None, enrolled_from=None
):
	"""Students of submitted, enabled enrollments matching the filters: [{student, student_name}].

	Band 0 (no transport) also takes enrollments without a band: production keeps those in TB0 groups."""
	enrollment = frappe.qb.DocType("Program Enrollment")
	student = frappe.qb.DocType("Student")

	band_match = enrollment.trip_band == band
	if band == "0":
		band_match = band_match | enrollment.trip_band.isnull() | (enrollment.trip_band == "")

	query = (
		frappe.qb.from_(enrollment)
		.join(student)
		.on(student.name == enrollment.student)
		.select(enrollment.student, student.student_name)
		.distinct()
		.where(enrollment.docstatus == 1)
		.where(enrollment.custom_disabled == 0)
		.where(enrollment.academic_year == academic_year)
		.where(enrollment.program == program)
		.where(band_match)
		.where(student.edu_branch == edu_branch)
		.where(student.enabled == 1)
		.orderby(student.student_name)
	)
	if academic_term:
		query = query.where(enrollment.academic_term == academic_term)
	if enrolled_from:
		query = query.where(enrollment.enrollment_date >= getdate(enrolled_from))
	return query.run(as_dict=True)


def sync_students(doc):
	"""Make the group's active students match the enrollments: add new students, set inactive those who
	no longer match, set active again those who match again. Rows are never deleted (history)."""
	wanted = {
		row.student: row.student_name
		for row in get_transport_students(
			doc.academic_year,
			doc.program,
			doc.custom_edu_branch,
			doc.custom_transport_band,
			doc.academic_term,
			doc.custom_enrolled_from,
		)
	}
	added, removed = [], []
	present = set()
	for row in doc.students:
		present.add(row.student)
		if row.student in wanted:
			if not row.active:
				row.active = 1
				added.append(row.student)
		elif row.active:
			row.active = 0
			removed.append(row.student)
	for student, student_name in wanted.items():
		if student not in present:
			doc.append("students", {"student": student, "student_name": student_name, "active": 1})
			added.append(student)
	return {
		"added": len(added),
		"removed": len(removed),
		"students": len(wanted),
		"changed": bool(added or removed),
		"added_students": added,
		"removed_students": removed,
	}


@frappe.whitelist()
def update_transport_group(student_group):
	"""Button "Update Students from Enrollments" on a Transport group."""
	doc = frappe.get_doc("Student Group", student_group)
	doc.check_permission("write")
	if doc.group_based_on != TRANSPORT:
		frappe.throw(_("Only Transport groups take their students from the enrollments."))
	result = sync_students(doc)
	if result["changed"]:
		doc.save()
	return result


# ------------------------------------------------------------------ names


def get_group_label(program):
	"""Program part of a group name, as in the 2026 and 2027 groups: KG programs by abbreviation (LKG, UKG,
	PKG), the others by name (GRADE I ... GRADE XII)."""
	abbreviation = frappe.db.get_value("Program", program, "program_abbreviation")
	return abbreviation if abbreviation and abbreviation.strip().upper().endswith("KG") else program


def make_group_name(edu_branch, academic_year, program, band, name_suffix=None):
	"""<branch>-<year>-<program label><suffix>-TB<band>, e.g. PPG-2027-GRADE II-TB2, NSG-2027-LKG1-TB0."""
	return f"{edu_branch}-{academic_year}-{get_group_label(program)}{(name_suffix or '').strip()}-TB{band}"


def get_free_group_name(name):
	"""`name`, or the first free of `name`-1, `name`-2, ... when another group already has it."""
	free, number = name, 0
	while frappe.db.exists("Student Group", free):
		number += 1
		free = f"{name}-{number}"
	return free


@frappe.whitelist()
def get_transport_group_name(edu_branch, academic_year, program, band, name_suffix=None):
	"""Suggested name for a new Transport group (form): {name, taken_name, taken_by}. taken_name is the usual
	name when another group (of type taken_by) already has it; name is then the next free one."""
	frappe.has_permission("Student Group", "create", throw=True)
	usual = make_group_name(edu_branch, academic_year, program, band, name_suffix)
	taken_by = frappe.db.get_value("Student Group", usual, "group_based_on")
	return {
		"name": get_free_group_name(usual),
		"taken_name": usual if taken_by else None,
		"taken_by": taken_by,
	}


# ------------------------------------------------------------------ Create Transport Groups (list action)


@frappe.whitelist()
def create_transport_groups(
	edu_branch,
	academic_year,
	programs=None,
	bands=None,
	enrolled_from=None,
	name_suffix=None,
	preview=1,
	groups=None,
):
	"""Create or update the Transport groups of a school and year: one group per program and band with
	enrollments. preview=1 only reports what would happen and proposes a free name for every new group.
	groups (with preview=0): the rows to save, [{program, band, group}], group being the name for a new
	group. Without it every group is saved under its usual name. Existing Transport groups (same filters)
	are updated and keep their name; a new group whose name is already taken is skipped."""
	frappe.has_permission("Student Group", "create", throw=True)
	frappe.has_permission("Program Enrollment", "read", throw=True)

	preview = frappe.utils.cint(preview)
	programs = frappe.parse_json(programs) if programs else get_enrolled_programs(edu_branch, academic_year)
	bands = [str(band) for band in (frappe.parse_json(bands) if bands else BANDS) if str(band) in BANDS]
	if not bands:
		frappe.throw(_("Select at least one transport band."))
	enrolled_from = getdate(enrolled_from) if enrolled_from else None
	if enrolled_from and not (name_suffix or "").strip():
		frappe.throw(_("Give a Name Suffix for late-joiner groups (e.g. 1), so their names differ."))

	chosen = None
	if groups and not preview:
		chosen = {
			(row["program"], str(row["band"])): (row.get("group") or "").strip()
			for row in frappe.parse_json(groups)
		}

	results = []
	for program in sorted(programs):
		for band in bands:
			if chosen is not None and (program, band) not in chosen:
				continue
			name = (chosen or {}).get((program, band)) or make_group_name(
				edu_branch, academic_year, program, band, name_suffix
			)
			result = plan_group(edu_branch, academic_year, program, band, enrolled_from, name, preview)
			if result:
				results.append(result)
	return results


def get_enrolled_programs(edu_branch, academic_year):
	enrollment = frappe.qb.DocType("Program Enrollment")
	student = frappe.qb.DocType("Student")
	return (
		frappe.qb.from_(enrollment)
		.join(student)
		.on(student.name == enrollment.student)
		.select(enrollment.program)
		.distinct()
		.where(enrollment.docstatus == 1)
		.where(enrollment.custom_disabled == 0)
		.where(enrollment.academic_year == academic_year)
		.where(student.edu_branch == edu_branch)
		.run(pluck=True)
	)


def find_transport_group(edu_branch, academic_year, program, band, enrolled_from):
	return frappe.db.get_value(
		"Student Group",
		{
			"group_based_on": TRANSPORT,
			"disabled": 0,
			"academic_year": academic_year,
			"academic_term": ["is", "not set"],
			"program": program,
			"custom_edu_branch": edu_branch,
			"custom_transport_band": band,
			"custom_enrolled_from": enrolled_from or ["is", "not set"],
		},
		"name",
	)


def plan_group(edu_branch, academic_year, program, band, enrolled_from, name, preview):
	"""Create or update one group (or, in preview, report what would happen). None when there is nothing to
	create."""
	row = {"program": program, "band": band}
	notes = []
	existing = find_transport_group(edu_branch, academic_year, program, band, enrolled_from)
	if existing:
		doc = frappe.get_doc("Student Group", existing)
		action = "Update"
	else:
		students = get_transport_students(academic_year, program, edu_branch, band, enrolled_from=enrolled_from)
		if not students:
			return None
		taken_by = frappe.db.get_value("Student Group", name, "group_based_on")
		if taken_by:
			notes.append(_("{0} already exists ({1}).").format(name, _(taken_by)))
			if not preview:
				return {**row, "group": name, "action": "Skip", "students": len(students), "note": notes[0]}
			name = get_free_group_name(name)
		doc = frappe.get_doc(
			{
				"doctype": "Student Group",
				"student_group_name": name,
				"group_based_on": TRANSPORT,
				"academic_year": academic_year,
				"program": program,
				"custom_edu_branch": edu_branch,
				"custom_transport_band": band,
				"custom_enrolled_from": enrolled_from,
			}
		)
		action = "Create"

	counts = sync_students(doc)
	if action == "Update" and not counts["changed"]:
		action = "No change"
	overlaps = get_overlaps(doc)
	if overlaps:
		notes.append(
			_("Also active in other groups of this program: {0}").format(
				", ".join(f"{group} ({len(students)})" for group, students in sorted(overlaps.items()))
			)
		)
	result = {
		**row,
		"group": doc.student_group_name,
		"action": action,
		**counts,
		"overlap": bool(overlaps),
		"note": " ".join(notes),
	}
	if preview or action == "No change":
		return result

	frappe.db.savepoint("transport_group")
	try:
		doc.save() if action == "Update" else doc.insert()
	except frappe.ValidationError as e:
		frappe.db.rollback(save_point="transport_group")
		frappe.clear_messages()
		result.update(action="Error", note=str(e))
	return result


def get_overlaps(doc):
	"""{other group: [students]} for the group's active students who are also active in another group of
	the same academic year and program (billed twice if both groups go into a Fee Schedule)."""
	active = [row.student for row in doc.students if row.active]
	if not active or not doc.program:
		return {}
	group = frappe.qb.DocType("Student Group")
	member = frappe.qb.DocType("Student Group Student")
	rows = (
		frappe.qb.from_(member)
		.join(group)
		.on(group.name == member.parent)
		.select(member.parent, member.student)
		.where(member.parenttype == "Student Group")
		.where(member.active == 1)
		.where(member.student.isin(active))
		.where(group.academic_year == doc.academic_year)
		.where(group.program == doc.program)
		.where(group.disabled == 0)
		.where(group.name != (doc.name or ""))
		.run(as_dict=True)
	)
	overlaps = {}
	for row in rows:
		overlaps.setdefault(row.parent, []).append(row.student)
	return overlaps

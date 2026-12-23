"""Enrollment checks of the current academic year: band groups, transport band, leavers and doubles."""

from collections import Counter, defaultdict

from frappe import _
from frappe.utils import cstr, formatdate

from thirvusoft_bpm.thirvusoft_bpm.custom.py.student_group import TRANSPORT
from thirvusoft_bpm.thirvusoft_bpm.data_exceptions.common import (
	get_band_group_records,
	get_band_members,
	get_current_year,
	get_enrollments,
	get_leaving_students,
)
from thirvusoft_bpm.thirvusoft_bpm.data_exceptions.registry import check, row

ROLES = ("Academics User", "Education Manager")


def enrollment_row(enrollment, year, problem, since=None):
	return row(
		"Program Enrollment",
		enrollment.name,
		problem,
		student=enrollment.student,
		edu_branch=enrollment.edu_branch,
		since=since or enrollment.joined,
		academic_year=year,
	)


def get_band(enrollment):
	"""An empty band means no transport: such students are in the TB0 groups."""
	return enrollment.trip_band or "0"


def get_groups_by_class(year, enrollments, members):
	"""{(school, program, band): [group]}. A Transport group says its school and program itself, also while
	it is empty. Any other group is of the school and program of most of its members; a student with two
	enrollments does not say which one the group is for."""
	count = Counter(e.student for e in enrollments)
	classes = defaultdict(Counter)
	for enrollment in enrollments:
		if count[enrollment.student] == 1:
			for group in members.get(enrollment.student, {}):
				classes[group][(enrollment.edu_branch, enrollment.program)] += 1

	groups = defaultdict(list)
	for group in sorted(get_band_group_records(year), key=lambda group: group.name):
		if group.group_based_on == TRANSPORT:
			school, program = group.custom_edu_branch, group.program
		elif group.name in classes:
			school, program = classes[group.name].most_common(1)[0][0]
		else:
			continue
		groups[(school, program, group.band)].append(group.name)
	return groups


@check(
	"E1",
	title="Enrolled, but in no band group",
	area="Enrollment",
	severity="High",
	roles=ROLES,
	description="Enrolled this year, but not active in any transport band group. Such a student gets no "
	"bill.",
	how_to_fix="Open the band group and click Update Students from Enrollments, or add the student there by "
	"hand. If the student left, tick Disabled on the enrollment.",
)
def not_in_band_group(days):
	year = get_current_year()
	enrollments = get_enrollments(year)
	members = get_band_members(year)
	leaving = get_leaving_students(enrollments)
	groups = get_groups_by_class(year, enrollments, members)
	# Programs that have a band group: one with students of theirs, or an empty Transport group.
	grouped = {(e.edu_branch, e.program) for e in enrollments if e.student in members}
	grouped |= {(school, program) for school, program, _band in groups}

	rows, whole_programs = [], defaultdict(list)
	for enrollment in enrollments:
		if enrollment.student in members or enrollment.student in leaving:
			continue
		school, program, band = enrollment.edu_branch, enrollment.program, get_band(enrollment)
		if (school, program) not in grouped:
			whole_programs[(school, program)].append(enrollment)
			continue
		names = groups.get((school, program, band))
		if names:
			problem = _("Enrolled in {0}, band {1}, but in no band group. Add the student to {2}.").format(
				program, band, f" {_('or')} ".join(names)
			)
		else:
			problem = _(
				"Enrolled in {0}, band {1}, but in no band group. No group for band {1} exists yet."
			).format(program, band)
		rows.append(enrollment_row(enrollment, year, problem))

	# One row for a program that has no band group yet, instead of one for each of its students.
	for (school, program), missing in whole_programs.items():
		rows.append(
			row(
				"Program",
				program,
				(
					_("{0} student enrolled in {1}, but no band group exists yet.")
					if len({e.student for e in missing}) == 1
					else _("{0} students enrolled in {1}, but no band group exists yet.")
				).format(len({e.student for e in missing}), program),
				part=school,
				edu_branch=school,
				since=min(e.joined for e in missing),
				academic_year=year,
			)
		)
	return rows


@check(
	"E2",
	title="Band group does not match the enrollment",
	area="Enrollment",
	severity="High",
	roles=ROLES,
	description="The band of the student's group differs from the Trip Band on the enrollment, so the wrong "
	"transport fee is billed.",
	how_to_fix="Correct the Trip Band on the enrollment, or move the student to the group of the right band.",
)
def wrong_band_group(days):
	year = get_current_year()
	enrollments = get_enrollments(year)
	members = get_band_members(year)
	# With two enrollments it is not known which band is meant: E6 reports those.
	count = Counter(e.student for e in enrollments)

	rows = []
	for enrollment in enrollments:
		if count[enrollment.student] > 1:
			continue
		band = get_band(enrollment)
		wrong = sorted(g for g, other in members.get(enrollment.student, {}).items() if other != band)
		if wrong:
			problem = _("Band {0} on the enrollment, but active in {1}.").format(band, ", ".join(wrong))
			rows.append(enrollment_row(enrollment, year, problem))
	return rows


@check(
	"E3",
	title="Left, but the enrollment is still active",
	area="Enrollment",
	severity="Medium",
	roles=ROLES,
	description="A Transfer Certificate was requested after this year's enrollment, but the enrollment is "
	"not disabled. The next bill run can bill the student again.",
	how_to_fix="If the student left, tick Disabled on the enrollment. If the student stays, cancel the "
	"Transfer Certificate request.",
)
def left_but_enrolled(days):
	year = get_current_year()
	enrollments = get_enrollments(year)
	members = get_band_members(year)
	leaving = get_leaving_students(enrollments)

	rows = []
	for enrollment in enrollments:
		request = leaving.get(enrollment.student)
		if not request:
			continue
		problem = _("Transfer Certificate requested on {0}, but the enrollment is not disabled.").format(
			formatdate(request.date)
		)
		groups = sorted(members.get(enrollment.student, {}))
		if groups:
			problem += " " + _("Still active in {0}.").format(", ".join(groups))
		rows.append(enrollment_row(enrollment, year, problem, since=request.date))
	return rows


@check(
	"E4",
	title="Transport band is missing or wrong",
	area="Enrollment",
	severity="Medium",
	roles=ROLES,
	description="The Trip Band is empty, or it is 0 (no transport) although a bus route, pickup or drop is "
	"filled in.",
	how_to_fix="Set the Trip Band on the enrollment (0 = no transport). If the student stopped using the "
	"bus, clear the route.",
)
def missing_transport_band(days):
	year = get_current_year()
	rows = []
	for enrollment in get_enrollments(year):
		band = cstr(enrollment.trip_band)
		route = enrollment.route_no or enrollment.drop_route
		uses_bus = route or enrollment.pickup_location or enrollment.drop_location
		if uses_bus and band in ("", "0"):
			if route:
				problem = _("Transport band is {0}, but bus route {1} is filled in.").format(
					band or _("empty"), route
				)
			else:
				problem = _("Transport band is {0}, but a pickup or drop is filled in.").format(
					band or _("empty")
				)
		elif not band:
			problem = _("Transport band is empty (0 = no transport).")
		else:
			continue
		rows.append(enrollment_row(enrollment, year, problem))
	return rows


@check(
	"E6",
	title="Enrolled twice in the same year",
	area="Enrollment",
	severity="Medium",
	roles=ROLES,
	description="The student has two active enrollments this year and can be billed twice.",
	how_to_fix="Tick Disabled on the enrollment that is no longer right.",
)
def enrolled_twice(days):
	year = get_current_year()
	per_student = defaultdict(list)
	for enrollment in get_enrollments(year):  # oldest first
		per_student[enrollment.student].append(enrollment)

	rows = []
	for enrollments in per_student.values():
		if len(enrollments) > 1:
			listed = f" {_('and')} ".join(f"{e.program} ({e.name})" for e in enrollments)
			problem = _("Enrolled twice this year: {0}.").format(listed)
			rows.append(enrollment_row(enrollments[0], year, problem))
	return rows

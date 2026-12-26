"""Program Enrollment customisations.

ENR-01: a student who leaves during the year cannot have the enrollment cancelled once invoices link to it,
so the enrollment is marked "Disabled" (allow on submit). A disabled enrollment takes the student out of
that year's student groups, so later bill runs skip the student, and the Program Enrollment Tool does not
promote the student to the next year.

ENR-02: the transport fields sit on their own "Transport" tab (layout below).
"""

import frappe
from education.education.api import enroll_student
from education.education.doctype.program_enrollment_tool.program_enrollment_tool import ProgramEnrollmentTool
from frappe import _
from frappe.utils import formatdate

REJECTED = "TCR Closed"  # state of a Transfer Certificate Request in the approval workflow

# Transport tab of the Program Enrollment form, in display order (custom/program_enrollment.json).
TRANSPORT_LAYOUT = (
	"custom_transport_tab",
	"trip_band",
	"custom_transport_column_break",
	"trip_distance",
	"custom_pickup_section",
	"pickup_location",
	"custom_pickup_column_break",
	"route_no",
	"custom_drop_section",
	"drop_location",
	"custom_drop_column_break",
	"drop_route",
)


def get_exited_students(students, academic_year, program=None):
	"""Students who left: all their submitted enrollments of the year are disabled, or, when a program is
	given, all their submitted enrollments of the year in that program are disabled."""
	students = list(set(students))
	if not students:
		return set()

	enrollments = frappe.get_all(
		"Program Enrollment",
		filters={"student": ["in", students], "academic_year": academic_year, "docstatus": 1},
		fields=["student", "program", "custom_disabled"],
	)

	def left(rows):
		disabled = {row.student for row in rows if row.custom_disabled}
		enabled = {row.student for row in rows if not row.custom_disabled}
		return disabled - enabled

	exited = left(enrollments)
	if program:
		exited |= left([row for row in enrollments if row.program == program])
	return exited


def get_retained_seats(students):
	"""{student: day until which the seat is kept} for students who left with a retained seat. A request that was
	rejected keeps the tick and is submitted too, but then the student stays (ENR-04)."""
	fields = ["admission_no as student", "custom_seat_retain_upto as until"]
	# The field comes with the approval workflow, not with the DocType.
	if frappe.db.has_column("Transfer Certificate Request", "workflow_state"):
		fields.append("workflow_state")
	rows = frappe.get_all(
		"Transfer Certificate Request",
		filters={
			"admission_no": ["in", list(students)],
			"docstatus": 1,
			"custom_seat_retain_upto": ["is", "set"],
		},
		fields=fields,
		order_by="custom_seat_retain_upto asc",
	)
	return {row.student: row.until for row in rows if row.get("workflow_state") != REJECTED}


def stop_retained_seat(doc, method=None):
	"""doc_events: Program Enrollment.validate (CLN-04, before a Client Script, which only the form knew)."""
	until = get_retained_seats([doc.student]).get(doc.student)
	if until:
		frappe.throw(
			_("{0} has left and the seat is retained until {1}, so there is no new enrollment.").format(
				doc.student, formatdate(until)
			),
			title=_("Seat Retention"),
		)


def on_update_after_submit(doc, method=None):
	"""doc_events: Program Enrollment.on_update_after_submit (ENR-01)."""
	if not doc.has_value_changed("custom_disabled"):
		return

	if doc.custom_disabled:
		groups = deactivate_in_student_groups(doc)
		if groups:
			message = _("{0} set inactive in student groups {1}: later bill runs skip the student.").format(
				doc.student, ", ".join(groups)
			)
		else:
			message = _("{0} is not active in any student group of {1}.").format(
				doc.student, doc.academic_year
			)
		doc.add_comment("Info", _("Enrollment disabled (student left). {0}").format(message))
		frappe.msgprint(message, title=_("Enrollment disabled"), indicator="orange")
	else:
		message = _(
			"The student is not added back to student groups automatically. Transport groups take the "
			"student back with Update Students from Enrollments; add the student to other groups by hand."
		)
		doc.add_comment("Info", _("Enrollment enabled again."))
		frappe.msgprint(message, title=_("Enrollment enabled again"), indicator="blue")


def deactivate_in_student_groups(enrollment):
	"""Set the student inactive in the student groups of the enrollment's academic year: the groups of its
	program, and all groups of the year when no other enabled enrollment of the year remains.
	Returns the group names."""
	still_enrolled = frappe.db.exists(
		"Program Enrollment",
		{
			"student": enrollment.student,
			"academic_year": enrollment.academic_year,
			"docstatus": 1,
			"custom_disabled": 0,
			"name": ["!=", enrollment.name],
		},
	)

	group = frappe.qb.DocType("Student Group")
	member = frappe.qb.DocType("Student Group Student")
	query = (
		frappe.qb.from_(member)
		.join(group)
		.on(group.name == member.parent)
		.select(member.name, member.parent)
		.where(member.parenttype == "Student Group")
		.where(member.student == enrollment.student)
		.where(member.active == 1)
		.where(group.academic_year == enrollment.academic_year)
	)
	if still_enrolled:
		query = query.where(group.program == enrollment.program)

	rows = query.run(as_dict=True)
	for row in rows:
		# Direct update: re-validating whole groups would fail on unrelated rows (e.g. disabled Students).
		frappe.db.set_value("Student Group Student", row.name, "active", 0)
	return sorted({row.parent for row in rows})


class CustomEnrollment(ProgramEnrollmentTool):
	@frappe.whitelist()
	def get_students(self):
		"""ENR-01: from Program Enrollment, list only students with a submitted or draft enrollment that is
		not disabled (core also lists cancelled enrollments, and a student twice after an amendment)."""
		students = super().get_students()
		if self.get_students_from != "Program Enrollment":
			return students

		filters = {
			"student": ["in", [row.student for row in students]],
			"program": self.program,
			"academic_year": self.academic_year,
			"docstatus": ["!=", 2],
			"custom_disabled": 0,
		}
		if self.academic_term:
			filters["academic_term"] = self.academic_term
		if self.student_batch:
			filters["student_batch_name"] = self.student_batch

		inactive = set(
			frappe.get_all(
				"Student",
				filters={"name": ["in", [row.student for row in students]], "enabled": 0},
				pluck="name",
			)
		)
		rows = frappe.get_all(
			"Program Enrollment",
			filters=filters,
			fields=["student", "student_name", "student_batch_name", "student_category"],
			order_by="creation asc",
		)
		# One row per student, from the latest enrollment.
		result = list({row.student: row for row in rows if row.student not in inactive}.values())
		# One of them in the list would stop the enrollment of the whole class.
		retained = get_retained_seats([row.student for row in result])
		if retained:
			names = [
				f"{row.student} {row.student_name}: {formatdate(retained[row.student])}"
				for row in result
				if row.student in retained
			]
			frappe.msgprint(
				_("Not in the list, because they have left and their seat is retained until:")
				+ "<br>"
				+ "<br>".join(names),
				title=_("Seat Retention"),
				indicator="orange",
			)
		result = [row for row in result if row.student not in retained]
		if not result:
			frappe.throw(_("No students Found"))
		return result

	@frappe.whitelist()
	def enroll_students(self):
		total = len(self.students)
		for i, stud in enumerate(self.students):
			frappe.publish_realtime(
				"program_enrollment_tool", dict(progress=[i + 1, total]), user=frappe.session.user
			)
			if stud.student:
				prog_enrollment = frappe.new_doc("Program Enrollment")
				prog_enrollment.student = stud.student
				prog_enrollment.student_name = stud.student_name
				prog_enrollment.student_category = stud.student_category
				prog_enrollment.program = self.new_program
				prog_enrollment.academic_year = self.new_academic_year
				prog_enrollment.academic_term = self.new_academic_term
				# Customisation
				prog_enrollment.mode_of_transportation = frappe.db.get_value('Program Enrollment',{'student':stud.student,'student_name':stud.student_name,'academic_year':self.academic_year,'program':self.program,'docstatus':['!=',2]},'mode_of_transportation')
				prog_enrollment.trip_distance = frappe.db.get_value('Program Enrollment',{'student':stud.student,'student_name':stud.student_name,'academic_year':self.academic_year,'program':self.program,'docstatus':['!=',2]},'trip_distance')
				prog_enrollment.trip_band =  frappe.db.get_value('Program Enrollment',{'student':stud.student,'student_name':stud.student_name,'academic_year':self.academic_year,'program':self.program,'docstatus':['!=',2]},'trip_band')
				prog_enrollment.pickup_location= frappe.db.get_value('Program Enrollment',{'student':stud.student,'student_name':stud.student_name,'academic_year':self.academic_year,'program':self.program,'docstatus':['!=',2]},'pickup_location')
				prog_enrollment.route_no= frappe.db.get_value('Program Enrollment',{'student':stud.student,'student_name':stud.student_name,'academic_year':self.academic_year,'program':self.program,'docstatus':['!=',2]},'route_no')
				prog_enrollment.drop_location = frappe.db.get_value('Program Enrollment',{'student':stud.student,'student_name':stud.student_name,'academic_year':self.academic_year,'program':self.program,'docstatus':['!=',2]},'drop_location')
				prog_enrollment.drop_route = frappe.db.get_value('Program Enrollment',{'student':stud.student,'student_name':stud.student_name,'academic_year':self.academic_year,'program':self.program,'docstatus':['!=',2]},'drop_route')
				# Customisation
				prog_enrollment.student_batch_name = (
					stud.student_batch_name if stud.student_batch_name else self.new_student_batch
				)
				prog_enrollment.save()
			elif stud.student_applicant:
				prog_enrollment = enroll_student(stud.student_applicant)
				prog_enrollment.academic_year = self.academic_year
				prog_enrollment.academic_term = self.academic_term
				prog_enrollment.student_batch_name = (
					stud.student_batch_name if stud.student_batch_name else self.new_student_batch
				)
				prog_enrollment.save()
		frappe.msgprint(_("{0} Students have been enrolled").format(total))

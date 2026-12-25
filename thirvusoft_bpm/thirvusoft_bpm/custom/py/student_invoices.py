"""BILL-31: invoices of a Fee Schedule for chosen students, for example a child who joined after the run.

The invoice is the same draft as in the run (items, installment type, previous dues, advances), only with its
own dates. A child who has a bill for the installment already is not offered and gets no second one.
"""

import frappe
from education.education.doctype.fee_schedule.fee_schedule import (
	get_customer_from_student,
	get_fees_mapped_doc,
)
from frappe import _
from frappe.query_builder.functions import Coalesce
from frappe.utils import getdate, strip_html

from thirvusoft_bpm.thirvusoft_bpm.custom.py.fee_advances import stop_on_setup_problems
from thirvusoft_bpm.thirvusoft_bpm.custom.py.program_enrollment import get_exited_students

MOST_AT_ONCE = 50


@frappe.whitelist()
def get_students(fee_schedule, txt=None):
	"""Students who can get an invoice of this schedule, for the dialog: first those of its student groups.
	The others are marked, because another branch or group can have another fee."""
	schedule = get_schedule(fee_schedule)
	text = (txt or "").strip().lower()
	members = get_group_students(schedule)
	found = [
		{
			"value": student,
			"label": student,
			"description": name if student in members else _("{0} (not in the student groups)").format(name),
		}
		for student, name in get_open_students(schedule).items()
		if text in f"{student} {name}".lower()
	]
	return sorted(found, key=lambda row: row["value"] not in members)[:MOST_AT_ONCE]


@frappe.whitelist()
def create_invoices(fee_schedule, students, posting_date, due_date):
	students = list(dict.fromkeys(frappe.parse_json(students)))
	if not students:
		frappe.throw(_("Choose at least one student."))
	if len(students) > MOST_AT_ONCE:
		frappe.throw(_("Choose at most {0} students at a time.").format(MOST_AT_ONCE))
	if getdate(due_date) < getdate(posting_date):
		frappe.throw(_("The due date cannot be before the posting date."))

	# Locked, so that a second click waits and then finds the invoices.
	schedule = get_schedule(fee_schedule, for_update=True)
	stop_on_setup_problems(schedule.company, schedule.get("custom_installment_type"))
	names, billed = get_enrolled_students(schedule), get_billed_students(schedule)

	result = {"created": [], "failed": []}
	for student in students:
		row = {"student": student, "student_name": names.get(student)}
		if student in billed:
			reason = _("Has a bill already: {0}").format(billed[student])
		elif student not in names:
			reason = _("Not enrolled in {0} for {1}, or left.").format(
				schedule.program, schedule.academic_year
			)
		else:
			row["invoice"], reason = create_invoice(schedule, student, posting_date, due_date)
		row["reason"] = reason
		result["failed" if reason else "created"].append(row)

	update_status(schedule)
	return result


def create_invoice(schedule, student, posting_date, due_date):
	"""(invoice, None) or (None, reason)."""
	messages = len(frappe.local.message_log)
	frappe.db.savepoint("student_invoice")
	try:
		invoice = get_fees_mapped_doc(
			fee_schedule=schedule.name,
			doctype="Sales Invoice",
			student_id=student,
			customer=get_customer_from_student(student),
		)
		invoice.update({"set_posting_time": 1, "posting_date": posting_date, "due_date": due_date})
		for item in invoice.items:
			item.update({"qty": 1, "cost_center": ""})  # as Education does it in the run
		invoice.insert()
		return invoice.name, None
	except frappe.PermissionError:
		raise
	except frappe.ValidationError as error:
		frappe.db.rollback(save_point="student_invoice")
		frappe.local.message_log = frappe.local.message_log[:messages]
		return None, strip_html(str(error))


def get_schedule(name, for_update=False):
	frappe.has_permission("Sales Invoice", "create", throw=True)
	schedule = frappe.get_doc("Fee Schedule", name, for_update=for_update)
	schedule.check_permission("read")
	if schedule.docstatus != 1:
		frappe.throw(_("Submit the Fee Schedule first."))
	if schedule.status == "In Process":
		frappe.throw(_("The invoices of this schedule are being created. Try again when that is done."))
	return schedule


def get_enrolled_students(schedule):
	"""{student: name} of the children in the program and year of the schedule who have not left."""
	filters = {"docstatus": 1, "program": schedule.program, "academic_year": schedule.academic_year}
	for field in ("academic_term", "student_category"):
		if schedule.get(field):
			filters[field] = schedule.get(field)
	rows = frappe.get_all(
		"Program Enrollment", filters=filters, fields=["student", "student_name"], order_by="student_name asc"
	)
	left = get_exited_students([row.student for row in rows], schedule.academic_year, schedule.program)
	return {row.student: row.student_name or "" for row in rows if row.student not in left}


def get_billed_students(schedule):
	"""{student: invoice} with a draft or submitted bill of this schedule or of its installment and year."""
	invoice, other = frappe.qb.DocType("Sales Invoice"), frappe.qb.DocType("Fee Schedule")
	enrollment = frappe.qb.DocType("Program Enrollment")
	same = invoice.fee_schedule == schedule.name
	installment = schedule.get("custom_installment_type")
	if installment:
		# An invoice made by hand has no schedule: then the year of the enrollment counts.
		same |= (invoice.custom_installment_type == installment) & (
			Coalesce(other.academic_year, enrollment.academic_year) == schedule.academic_year
		)
	rows = (
		frappe.qb.from_(invoice)
		.left_join(other)
		.on(other.name == invoice.fee_schedule)
		.left_join(enrollment)
		.on(enrollment.name == invoice.program_enrollment)
		.select(invoice.student, invoice.name)
		.where(invoice.docstatus < 2)
		.where(invoice.is_return == 0)
		.where(invoice.company == schedule.company)
		.where(same)
	).run()
	return {student: name for student, name in rows if student}


def get_open_students(schedule):
	billed = get_billed_students(schedule)
	return {
		student: name for student, name in get_enrolled_students(schedule).items() if student not in billed
	}


def get_group_students(schedule):
	groups = [row.student_group for row in schedule.student_groups if row.student_group]
	return set(
		frappe.get_all(
			"Student Group Student",
			filters={"parenttype": "Student Group", "parent": ["in", groups], "active": 1},
			pluck="student",
		)
	)


def update_status(schedule):
	"""When the last child of the groups has a bill, the button for the whole schedule goes away."""
	if schedule.status == "Invoice Pending" and not get_group_students(schedule) & set(
		get_open_students(schedule)
	):
		schedule.db_set("status", "Invoice Created")


def stop_if_invoices_exist(schedule):
	"""Education creates an invoice for every child in the groups, also for one who has it already."""
	existing = frappe.db.count(
		"Sales Invoice", {"fee_schedule": schedule.name, "docstatus": ["<", 2], "is_return": 0}
	)
	if existing:
		frappe.throw(
			_(
				"No invoices were created. Some children have one from this schedule already ({0}) and would "
				"get a second one. Use <b>Invoices for Students</b> for the others, or delete the drafts first."
			).format(existing),
			title=_("Invoices exist"),
		)

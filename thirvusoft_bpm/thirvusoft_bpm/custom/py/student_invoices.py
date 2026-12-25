"""BILL-31: bills of a Fee Schedule for chosen students, for example a child who joined after the run.

A Full Year schedule makes Sales Orders (BILL-22), every other schedule Sales Invoices.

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

from thirvusoft_bpm.thirvusoft_bpm.custom.py.bill_run import FULL_YEAR
from thirvusoft_bpm.thirvusoft_bpm.custom.py.fee_advances import stop_on_setup_problems
from thirvusoft_bpm.thirvusoft_bpm.custom.py.program_enrollment import get_exited_students

MOST_AT_ONCE = 50


def get_bill_doctype(schedule):
	return "Sales Order" if schedule.get("custom_installment_type") == FULL_YEAR else "Sales Invoice"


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

	result = {"doctype": get_bill_doctype(schedule), "created": [], "failed": []}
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
		return make_bill(schedule, student, posting_date, due_date).name, None
	except frappe.PermissionError:
		raise
	except frappe.ValidationError as error:
		frappe.db.rollback(save_point="student_invoice")
		frappe.local.message_log = frappe.local.message_log[:messages]
		return None, strip_html(str(error))


def make_bill(schedule, student, posting_date, due_date):
	"""The saved draft."""
	doctype = get_bill_doctype(schedule)
	bill = get_fees_mapped_doc(
		fee_schedule=schedule.name,
		doctype=doctype,
		student_id=student,
		customer=get_customer_from_student(student),
	)
	if doctype == "Sales Order":
		bill.update({"transaction_date": posting_date, "delivery_date": due_date})
		for item in bill.items:
			item.update({"qty": 1, "delivery_date": due_date})
	else:
		bill.update({"set_posting_time": 1, "posting_date": posting_date, "due_date": due_date})
		for item in bill.items:
			item.update({"qty": 1, "cost_center": ""})  # as Education does it in the run
	bill.insert()
	return bill


def get_schedule(name, for_update=False):
	schedule = frappe.get_doc("Fee Schedule", name, for_update=for_update)
	frappe.has_permission(get_bill_doctype(schedule), "create", throw=True)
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
	found = {}
	if get_bill_doctype(schedule) == "Sales Order":
		order = frappe.qb.DocType("Sales Order")
		found = dict(
			(
				frappe.qb.from_(order)
				.join(other)
				.on(other.name == order.fee_schedule)
				.select(order.student, order.name)
				.where(order.docstatus < 2)
				.where(order.company == schedule.company)
				.where(order.custom_installment_type == installment)
				.where(other.academic_year == schedule.academic_year)
			).run()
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
	return {student: name for student, name in (*rows, *found.items()) if student}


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
	if schedule.status in ("Invoice Pending", "Order Pending") and not get_group_students(schedule) & set(
		get_open_students(schedule)
	):
		schedule.db_set("status", get_created_status(schedule))


def get_created_status(schedule):
	return "Order Created" if get_bill_doctype(schedule) == "Sales Order" else "Invoice Created"


def stop_if_invoices_exist(schedule):
	"""Education creates an invoice for every child in the groups, also for one who has it already."""
	filters = {"fee_schedule": schedule.name, "docstatus": ["<", 2]}
	existing = frappe.db.count("Sales Invoice", {**filters, "is_return": 0})
	if get_bill_doctype(schedule) == "Sales Order":
		existing += frappe.db.count("Sales Order", filters)
	if existing:
		frappe.throw(
			_(
				"Nothing was created. Some children have a bill from this schedule already ({0}) and would get a "
				"second one. Use <b>{1}</b> for the others, or delete the drafts first."
			).format(
				existing,
				_("Orders for Students")
				if get_bill_doctype(schedule) == "Sales Order"
				else _("Invoices for Students"),
			),
			title=_("Bills exist"),
		)

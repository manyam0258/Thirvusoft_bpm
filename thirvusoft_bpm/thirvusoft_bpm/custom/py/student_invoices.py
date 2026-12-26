"""BILL-31, BILL-35: the bills of a Fee Schedule, for all children of its student groups, or for chosen ones, for
example a child who joined after the run.

A Full Year schedule makes Sales Orders (BILL-22), every other schedule with an installment Sales Invoices. "Create
Sales Order" in Education Settings decides only about schedules without an installment (BILL-34).

- A child gets each bill once: see `get_billed_students`.
- Each bill is saved on its own: see `create_bill`. A problem of one child does not stop the others, and what is
  done stays when the work is interrupted. The next click makes only what is missing.
"""

import frappe
from education.education.doctype.fee_schedule.fee_schedule import (
	get_customer_from_student,
	get_fees_mapped_doc,
)
from education.education.doctype.fee_schedule.fee_schedule import get_students as get_members
from frappe import _
from frappe.query_builder.functions import Coalesce
from frappe.utils import cint, getdate, strip_html
from frappe.utils.background_jobs import is_job_enqueued

from thirvusoft_bpm.thirvusoft_bpm.custom.py.bill_run import FULL_YEAR
from thirvusoft_bpm.thirvusoft_bpm.custom.py.fee_advances import stop_on_setup_problems
from thirvusoft_bpm.thirvusoft_bpm.custom.py.program_enrollment import get_exited_students
from thirvusoft_bpm.thirvusoft_bpm.custom.py.transactions import CONFLICTS, own_transaction, try_again

MOST_AT_ONCE = 50


def get_bill_doctype(schedule):
	installment = schedule.get("custom_installment_type")
	if installment:
		makes_orders = installment == FULL_YEAR
	else:
		makes_orders = cint(frappe.db.get_single_value("Education Settings", "create_so"))
	return "Sales Order" if makes_orders else "Sales Invoice"


# ------------------------------------------------------------------ bills for chosen children


@frappe.whitelist()
def get_students(fee_schedule, txt=None):
	"""Students who can get an invoice of this schedule, for the dialog: first those of its student groups.
	The others are marked, because another branch or group can have another fee."""
	schedule = get_schedule(fee_schedule)
	text = (txt or "").strip().lower()
	members, billed = get_group_students(schedule), get_billed_students(schedule)
	found = [
		{
			"value": student,
			"label": student,
			"description": name if student in members else _("{0} (not in the student groups)").format(name),
		}
		for student, name in get_enrolled_students(schedule).items()
		if student not in billed and text in f"{student} {name}".lower()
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

	schedule = get_schedule(fee_schedule)
	stop_on_setup_problems(schedule.company, schedule.get("custom_installment_type"))
	names = get_enrolled_students(schedule)

	result = {"doctype": get_bill_doctype(schedule), "created": [], "failed": []}
	for student in students:
		row = {"student": student, "student_name": names.get(student)}
		if student in names:
			row["invoice"], reason = create_bill(schedule, student, posting_date, due_date)
		else:
			reason = _("Not enrolled in {0} for {1}, or left.").format(
				schedule.program, schedule.academic_year
			)
		row["reason"] = reason
		result["failed" if reason else "created"].append(row)

	update_status(schedule)
	return result


def get_schedule(name):
	schedule = frappe.get_doc("Fee Schedule", name)
	schedule.check_permission("read")
	check_schedule(schedule)
	return schedule


def check_schedule(schedule):
	frappe.has_permission(get_bill_doctype(schedule), "create", throw=True)
	if schedule.docstatus != 1:
		frappe.throw(_("Submit the Fee Schedule first."))
	if is_creating(schedule):
		frappe.throw(_("The bills of this schedule are being created. Try again when that is done."))


def get_job_id(schedule):
	return f"fee_schedule::{schedule.name}"


def is_creating(schedule):
	"""The status alone does not tell: it stays "In Process" when the job was interrupted, for example by an
	update of the site."""
	return schedule.status == "In Process" and is_job_enqueued(get_job_id(schedule))


# ------------------------------------------------------------------ one bill


def create_bill(schedule, student, posting_date, due_date, submit=False):
	"""(name, None) or (None, reason). A conflict that does not go away is raised: it is not about this child."""

	def save():
		with own_transaction():
			# The bills of a company share one number series, so one bill at a time. This lock comes first: what
			# others saved while we waited is then seen by the check, and by the database when it takes the
			# next number.
			frappe.db.get_value("Company", schedule.company, "name", for_update=True)
			existing = get_billed_students(schedule, student).get(student)
			if existing:
				frappe.throw(_("Has a bill already: {0}").format(existing.name))
			bill = make_bill(schedule, student, posting_date, due_date)
			if submit:
				bill.submit()
			return bill.name

	messages = len(frappe.local.message_log)
	try:
		return try_again(save), None
	except (frappe.PermissionError, *CONFLICTS):
		raise
	except Exception as error:
		frappe.local.message_log = frappe.local.message_log[:messages]
		if not isinstance(error, frappe.ValidationError):
			frappe.log_error(
				title=f"No bill for {student}",
				reference_doctype="Fee Schedule",
				reference_name=schedule.name,
			)
		return None, get_reason(error)


def get_reason(error):
	if isinstance(error, CONFLICTS):
		return _("Other work kept the database busy. Try again in a few minutes.")
	return strip_html(str(error)).strip() or type(error).__name__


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
			item.delivery_date = due_date
	else:
		bill.update({"set_posting_time": 1, "posting_date": posting_date, "due_date": due_date})
	for item in bill.items:
		# Empty, so that ERPNext takes the cost center of the item. A new row starts with the general one of the
		# Company. Education empties it on invoices only.
		item.update({"qty": 1, "cost_center": ""})
	bill.insert()
	return bill


# ------------------------------------------------------------------ who gets a bill, who has one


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


def get_group_students(schedule):
	"""{student: name} of the children the schedule is for: in its student groups, enrolled for the year, not
	left. Each child once, because some have two enrollments."""
	found = {}
	for group in schedule.student_groups:
		for row in get_members(
			group.student_group, schedule.academic_year, schedule.academic_term, schedule.student_category
		):
			found.setdefault(row.student, row.student_name or "")
	left = get_exited_students(found, schedule.academic_year, schedule.program)
	return {student: name for student, name in found.items() if student not in left}


def get_billed_students(schedule, student=None):
	"""{student: bill} with a draft or submitted bill of this schedule, or of its installment, year and company.
	With `student` only for this child, which is quick.

	The installment alone does not decide: Annual Fee and Late Fees run under an installment too. So the bill must
	have a fee item in common with this schedule, or come from the schedule of another program: a child with two
	enrollments pays only once.
	"""
	customer = frappe.db.get_value("Student", student, "customer") if student else None
	if student and not customer:
		return {}
	rows = get_same_invoices(schedule, customer)
	if get_bill_doctype(schedule) == "Sales Order":
		rows += get_same_orders(schedule, customer)
	return {row.student: row for row in rows if row.student}


def get_same_invoices(schedule, customer=None):
	invoice, item = frappe.qb.DocType("Sales Invoice"), frappe.qb.DocType("Sales Invoice Item")
	other, enrollment = frappe.qb.DocType("Fee Schedule"), frappe.qb.DocType("Program Enrollment")
	items = [row.item for row in schedule.components if row.item] or [""]
	has_same_item = item.name.isnotnull()

	same = (invoice.fee_schedule == schedule.name) & has_same_item
	installment = schedule.get("custom_installment_type")
	if installment:
		same_fees = has_same_item
		if schedule.program:
			same_fees |= other.program != schedule.program
		# An invoice made by hand has no schedule: then the year of the enrollment counts.
		year = Coalesce(other.academic_year, enrollment.academic_year)
		same |= (
			(invoice.custom_installment_type == installment) & (year == schedule.academic_year) & same_fees
		)

	query = (
		frappe.qb.from_(invoice)
		.left_join(other)
		.on(other.name == invoice.fee_schedule)
		.left_join(enrollment)
		.on(enrollment.name == invoice.program_enrollment)
		.left_join(item)
		.on((item.parent == invoice.name) & item.item_code.isin(items))
		.select(invoice.student, invoice.name, invoice.fee_schedule, invoice.program)
		.distinct()
		.where(invoice.docstatus < 2)
		.where(invoice.is_return == 0)
		.where(invoice.company == schedule.company)
		.where(same)
	)
	if customer:
		query = query.where(invoice.customer == customer)
	return query.run(as_dict=True)


def get_same_orders(schedule, customer=None):
	order, other = frappe.qb.DocType("Sales Order"), frappe.qb.DocType("Fee Schedule")
	same = order.fee_schedule == schedule.name
	installment = schedule.get("custom_installment_type")
	if installment:
		same |= (order.custom_installment_type == installment) & (
			other.academic_year == schedule.academic_year
		)
	query = (
		frappe.qb.from_(order)
		.join(other)
		.on(other.name == order.fee_schedule)
		.select(order.student, order.name, order.fee_schedule, order.program)
		.where(order.docstatus < 2)
		.where(order.company == schedule.company)
		.where(same)
	)
	if customer:
		query = query.where(order.customer == customer)
	return query.run(as_dict=True)


# ------------------------------------------------------------------ status of the schedule


def update_status(schedule):
	"""When the last child of the groups has a bill, the button for the whole schedule goes away."""
	if schedule.status not in ("Invoice Pending", "Order Pending", "Failed"):
		return
	if not get_group_students(schedule).keys() - get_billed_students(schedule).keys():
		schedule.db_set({"status": get_created_status(schedule), "error_log": None})


def get_created_status(schedule):
	return "Order Created" if get_bill_doctype(schedule) == "Sales Order" else "Invoice Created"

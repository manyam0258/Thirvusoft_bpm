import erpnext
import frappe
from education.education.doctype.fee_schedule.fee_schedule import FeeSchedule, get_students
from frappe import _
from frappe.model.mapper import get_mapped_doc
from frappe.query_builder.functions import Sum
from frappe.utils import cint, flt, strip_html

from thirvusoft_bpm.thirvusoft_bpm.custom.py.fee_advances import stop_on_setup_problems
from thirvusoft_bpm.thirvusoft_bpm.custom.py.student_invoices import (
	get_bill_doctype,
	get_created_status,
	make_bill,
	stop_if_invoices_exist,
)


class CustomFeeSchedule(FeeSchedule):
	@frappe.whitelist()
	def create_fees(self):
		"""Checks before anything is created or queued: errors of the job show only in the schedule."""
		stop_on_setup_problems(self.company, self.get("custom_installment_type"))
		stop_if_invoices_exist(self)
		if get_bill_doctype(self) == "Sales Order":
			self.create_orders()
		else:
			super().create_fees()

	def create_orders(self):
		"""BILL-22. Education has one switch "Create Sales Order" for all schedules; here only Full Year."""
		self.db_set("status", "In Process")
		show_progress(0, reload=1)
		if sum(cint(row.total_students) for row in self.student_groups) > 10:
			frappe.msgprint(
				_("The orders are created in the background. An error would be shown in this schedule.")
			)
			frappe.enqueue(
				create_orders, queue="default", timeout=6000, fee_schedule=self.name, enqueue_after_commit=True
			)
		else:
			create_orders(self.name)

	def get_status(self):
		status = super().get_status()
		if self.docstatus == 1 and get_bill_doctype(self) == "Sales Order":
			return "Order Pending"
		return status

	def get_dashboard_info(self):
		if get_bill_doctype(self) != "Sales Order" or self.status != "Order Created":
			return super().get_dashboard_info()
		order = frappe.qb.DocType("Sales Order")
		rows = (
			frappe.qb.from_(order)
			.select(order.custom_paid_on.isnull(), Sum(order.custom_net_payable))
			.where(order.fee_schedule == self.name)
			.where(order.docstatus == 1)
			.where(order.custom_net_payable > 0)
			.groupby(order.custom_paid_on.isnull())
		).run()
		amounts = {cint(is_open): flt(amount) for is_open, amount in rows}
		return {
			"total_paid": amounts.get(0, 0),
			"total_unpaid": amounts.get(1, 0),
			"currency": erpnext.get_company_currency(self.company),
		}


def show_progress(percent, reload=0):
	frappe.publish_realtime(
		"fee_schedule_progress", {"progress": percent, "reload": reload}, user=frappe.session.user
	)


def create_orders(fee_schedule):
	"""One draft order per child, all or none, as Education does it with invoices."""
	schedule = frappe.get_doc("Fee Schedule", fee_schedule)
	students = {}
	for group in schedule.student_groups:
		for row in get_students(
			group.student_group, schedule.academic_year, schedule.academic_term, schedule.student_category
		):
			students.setdefault(row.student, row.student_name)

	frappe.db.savepoint("full_year_orders")
	try:
		if not students:
			frappe.throw(_("Please setup Students under Student Groups"))
		for done, student in enumerate(students, start=1):
			make_bill(schedule, student, schedule.posting_date, schedule.due_date)
			show_progress(int(done * 100 / len(students)))
		values = {"status": get_created_status(schedule), "error_log": None}
	except Exception as error:
		frappe.db.rollback(save_point="full_year_orders")
		frappe.log_error(
			title="Full Year orders not created", reference_doctype="Fee Schedule", reference_name=fee_schedule
		)
		who = f"{student} {students[student] or ''}: " if students else ""
		values = {"status": "Failed", "error_log": who + strip_html(str(error))}
	frappe.db.set_value("Fee Schedule", fee_schedule, values)
	show_progress(100, reload=1)


@frappe.whitelist()
def get_fee_structure(source_name, target_doc=None):
	return get_mapped_doc(
		"Fee Structure",
		source_name,
		{
			"Fee Structure": {"doctype": "Fee Schedule", "field_no_map": ["naming_series"]},
			"Fee Component": {
				"doctype": "Fee Component",
				"field_map": {
					"fees_category": "fees_category",
					"amount": "amount",
					"discount": "discount",
					"total": "total",
				},
			},
		},
		ignore_permissions=True,
	)

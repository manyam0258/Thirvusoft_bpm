import erpnext
import frappe
from education.education.doctype.fee_schedule.fee_schedule import FeeSchedule
from frappe import _
from frappe.model.mapper import get_mapped_doc
from frappe.query_builder.functions import Sum
from frappe.utils import cint, flt, nowdate

from thirvusoft_bpm.thirvusoft_bpm.custom.py.bill_run import FULL_YEAR
from thirvusoft_bpm.thirvusoft_bpm.custom.py.fee_advances import stop_on_setup_problems
from thirvusoft_bpm.thirvusoft_bpm.custom.py.student_invoices import (
	check_schedule,
	create_bill,
	get_bill_doctype,
	get_billed_students,
	get_created_status,
	get_group_students,
	get_job_id,
	get_reason,
	is_creating,
)

MOST_IN_REQUEST = 10  # as Education does it: more children than this are billed in the background


class CustomFeeSchedule(FeeSchedule):
	def onload(self):
		super().onload()
		# For the button. Education's own one needs the right to read Education Settings, which accounts do not
		# have on v16, and it is missing after a run that failed or was interrupted.
		self.set_onload("bill_doctype", get_bill_doctype(self))
		self.set_onload("is_creating", is_creating(self))

	@frappe.whitelist()
	def create_fees(self):
		"""BILL-35: replaces Education's version, which makes all bills in one long transaction, bills a child with
		two enrollments twice and cannot be started again. Checks first: errors of the job show only in the
		schedule."""
		check_schedule(self)
		stop_on_setup_problems(self.company, self.get("custom_installment_type"))
		children, billed = get_group_students(self), get_billed_students(self)
		if not children:
			frappe.throw(_("There is no enrolled child in the student groups of this schedule."))
		missing = children.keys() - billed.keys()
		if not missing and self.name not in {billed[child].fee_schedule for child in children}:
			example = billed[next(iter(children))].name
			frappe.throw(
				_("Nothing was created. All {0} children have this bill already, for example {1}.").format(
					len(children), example
				),
				title=_("Bills exist"),
			)

		self.db_set({"status": "In Process", "error_log": None})
		show_progress(0, reload=1)
		in_background = len(missing) > MOST_IN_REQUEST
		if in_background:
			frappe.msgprint(
				_(
					"The bills are created in the background. If a child gets none, the reason is shown in this "
					"schedule."
				)
			)
			frappe.enqueue(
				create_bills,
				queue="default",
				timeout=6000,
				job_id=get_job_id(self),
				deduplicate=True,
				enqueue_after_commit=True,
				fee_schedule=self.name,
			)
		else:
			create_bills(self.name)

		# The form shows what this answer brings.
		self.reload()
		self.onload()
		self.set_onload("is_creating", in_background)

	def get_status(self):
		if self.docstatus == 1:
			return "Order Pending" if get_bill_doctype(self) == "Sales Order" else "Invoice Pending"
		return super().get_status()

	def get_dashboard_info(self):
		if self.get("custom_installment_type") != FULL_YEAR or self.status != "Order Created":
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
	# A reload waits for the commit, or the form would show the status from before.
	frappe.publish_realtime(
		"fee_schedule_progress",
		{"progress": percent, "reload": reload},
		user=frappe.session.user,
		after_commit=bool(reload),
	)


def create_bills(fee_schedule):
	"""A bill for every child of the student groups who has none. Drafts, unless Education Settings submit them."""
	schedule = frappe.get_doc("Fee Schedule", fee_schedule)
	doctype = get_bill_doctype(schedule)
	posting_date = schedule.posting_date
	if doctype == "Sales Invoice" and not get_setting("sales_invoice_posting_date_fee_schedule"):
		posting_date = nowdate()
	submit = get_setting(f"auto_submit_{frappe.scrub(doctype)}")

	billed = get_billed_students(schedule)
	missing = [child for child in get_group_students(schedule) if child not in billed]
	reasons, stopped = {}, None
	try:
		for done, child in enumerate(missing, start=1):
			reasons[child] = create_bill(schedule, child, posting_date, schedule.due_date, submit)[1]
			show_progress(int(done * 100 / len(missing)))
	except Exception as error:
		# Not the fault of one child. The bills that are saved stay.
		stopped = get_reason(error)
		frappe.log_error(
			title="Bills not created", reference_doctype="Fee Schedule", reference_name=fee_schedule
		)
	show_result(schedule, reasons, stopped)


def get_setting(fieldname):
	return cint(frappe.db.get_single_value("Education Settings", fieldname))


def show_result(schedule, reasons, stopped):
	"""The status, and in the Error Log who has no bill and why."""
	children, billed = get_group_students(schedule), get_billed_students(schedule)
	missing = [child for child in children if child not in billed]
	lines = []
	if missing:
		lines.append(
			_(
				"{0} of {1} children have no bill. Correct the reason and create the bills again: only the missing "
				"ones are made."
			).format(len(missing), len(children))
		)
		by_reason = {}
		for child in missing:
			by_reason.setdefault(reasons.get(child) or stopped or "", []).append(f"{child} {children[child]}")
		lines += [f"- {reason}: {', '.join(names)}" for reason, names in by_reason.items()]

	elsewhere = [
		f"- {child} {children[child]}: {billed[child].name} ({billed[child].program or ''})"
		for child in children
		if child in billed and billed[child].fee_schedule != schedule.name
	]
	if elsewhere:
		lines += [_("Left out, because they have this bill already:"), *elsewhere]

	frappe.db.set_value(
		"Fee Schedule",
		schedule.name,
		{
			"status": "Failed" if missing else get_created_status(schedule),
			"error_log": "\n".join(lines) or None,
		},
	)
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

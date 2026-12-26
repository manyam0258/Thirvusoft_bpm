"""CLN-04: a draft receipt for every online payment, for accounts to check and submit.

Every 5 minutes. Before, the Server Script "Payment entry automations" on the site did this for invoices, and
BILL-22 for Full Year orders. Nothing is submitted here, and no payment is left out without a trace.
"""

import json

import frappe
from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import get_accounting_dimensions
from erpnext.accounts.party import get_party_account
from frappe import _
from frappe.utils import flt, nowdate

from thirvusoft_bpm.thirvusoft_bpm.custom.py.full_year import get_order_total

BILLS = ("Sales Invoice", "Sales Order")


def prepare_receipts():
	"""scheduler_events, every 5 minutes."""
	log, request = frappe.qb.DocType("Integration Request"), frappe.qb.DocType("Payment Request")
	payments = (
		frappe.qb.from_(log)
		.join(request)
		.on(request.name == log.reference_docname)
		.select(log.name, log.data, log.reference_docname)
		.where(log.status == "Completed")
		.where(log.custom_payment_created == 0)
		.where(log.reference_doctype == "Payment Request")
		.where(request.reference_doctype.isin(BILLS))
	).run(as_dict=True)
	for payment in payments:
		frappe.db.savepoint("online_receipt")
		try:
			prepare_receipt(payment)
			frappe.db.set_value("Integration Request", payment.name, "custom_payment_created", 1, update_modified=False)
		except Exception:
			frappe.db.rollback(save_point="online_receipt")
			report_once(payment.name)
		frappe.db.commit()


def report_once(name):
	"""The payment is tried again every 5 minutes, but one entry in the Error Log is enough."""
	known = {"reference_doctype": "Integration Request", "reference_name": name}
	if not frappe.db.exists("Error Log", known):
		frappe.log_error(title="Online payment: receipt not prepared", **known)


def prepare_receipt(payment):
	reference_no = json.loads(payment.data or "{}").get("razorpay_payment_id")
	if not reference_no:
		frappe.throw(f"No payment id in Integration Request {payment.name}")
	if frappe.db.exists("Payment Entry", {"reference_no": reference_no, "docstatus": ["<", 2]}):
		return None

	request = frappe.get_doc("Payment Request", payment.reference_docname)
	bill = frappe.get_doc(request.reference_doctype, request.reference_name)
	receipt = frappe.new_doc("Payment Entry")
	receipt.update(
		{
			"payment_type": "Receive",
			"company": request.company,
			"mode_of_payment": request.mode_of_payment,
			"party_type": "Customer",
			"party": bill.customer,
			"party_name": bill.customer_name,
			"paid_from": bill.get("debit_to") or get_party_account("Customer", bill.customer, bill.company),
			"paid_to": request.payment_account,
			"paid_amount": request.grand_total,
			"received_amount": request.grand_total,
			"source_exchange_rate": 1,
			"target_exchange_rate": 1,
			"reference_no": reference_no,
			"reference_date": nowdate(),
			"remarks": _("Paid online for {0}, Payment Request {1}").format(bill.name, request.name),
			"custom_remarks": 1,
		}
	)
	if bill.doctype == "Sales Order":
		# The Full Year discount needs them. On receipts of invoices accounts leave them empty.
		dimensions = ["cost_center", *get_accounting_dimensions()]
		receipt.update({dimension: bill.get(dimension) for dimension in dimensions})
	series = get_series(request)
	if series:
		receipt.naming_series = series
	# What is more than the open amount (previous dues, gateway charge, a bill that is paid already) stays
	# unallocated for accounts.
	open_amount = get_open_amount(bill)
	if open_amount > 0:
		receipt.append(
			"references",
			{
				"reference_doctype": bill.doctype,
				"reference_name": bill.name,
				"total_amount": get_order_total(bill),
				"outstanding_amount": open_amount,
				"allocated_amount": min(open_amount, flt(request.grand_total)),
			},
		)
	receipt.insert(ignore_permissions=True)
	return receipt


def get_open_amount(bill):
	if bill.docstatus != 1:
		return 0
	if bill.doctype == "Sales Order":
		return get_order_total(bill) - flt(bill.advance_paid)
	return flt(bill.outstanding_amount)


def get_series(request):
	"""The number series used last for online payments of this company: first one that takes the fiscal year
	by itself (.FY.), because a series with a typed year is wrong after 31 March."""
	options = (frappe.get_meta("Payment Entry").get_field("naming_series").options or "").split("\n")
	yearly = [option for option in options if ".FY." in option]
	return (yearly and get_last_series(request, naming_series=["in", yearly])) or get_last_series(request)


def get_last_series(request, **filters):
	filters |= {
		"company": request.company,
		"mode_of_payment": request.mode_of_payment,
		"payment_type": "Receive",
		"docstatus": ["<", 2],
	}
	return frappe.db.get_value("Payment Entry", filters, "naming_series", order_by="creation desc")

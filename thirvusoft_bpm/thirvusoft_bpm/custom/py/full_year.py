"""BILL-22: the Full Year offer as one Sales Order for the whole year.

Rules (user, 2026-12-25): the order shows previous dues and advances as the invoice does. There is no part
payment: a family pays the full amount or takes Installment I. What is paid is an advance, which accounts use
for Installment I, II and III. So the order has no ledger entries and is never billed.

- Amounts: `get_amounts` reads the General Ledger, also for bills that are submitted already.
- Receipt: linked to the order, booked on the advance account. The discount of the order goes on the receipt
  that completes the full amount, never on a part.
- Paid On marks a paid order. ERPNext's Advance Paid cannot: it goes down when an installment uses the money.
"""

import json

import frappe
from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import get_accounting_dimensions
from erpnext.accounts.party import get_party_account
from frappe import _
from frappe.utils import (
	add_days,
	cint,
	flt,
	fmt_money,
	getdate,
	nowdate,
	round_based_on_smallest_currency_fraction,
)

from thirvusoft_bpm.thirvusoft_bpm.custom.py.bill_run import FULL_YEAR, TERM_INSTALLMENTS
from thirvusoft_bpm.thirvusoft_bpm.custom.py.fee_advances import get_balances
from thirvusoft_bpm.thirvusoft_bpm.custom.py.sales_invoice import fetch_discount, get_guardian_details

FIRST_INSTALLMENT = TERM_INSTALLMENTS[0]
DAYS_FOR_BOOKING = 7  # a bank transfer of the last day is booked some days later
PAID_ONLINE = ("Authorized", "Completed")


def is_full_year_order(doc):
	return doc.doctype == "Sales Order" and doc.get("custom_installment_type") == FULL_YEAR


def get_order_total(order):
	return flt(order.rounded_total) or flt(order.grand_total)


# ---------------------------------------------------------------- amounts


def get_amounts(orders, company):
	"""{order name: previous, advance, net, installment_paid}. The orders need name, customer, currency,
	fee_schedule and the totals.

	The installments of the year are part of the offer: what is open on them is no previous due, and what is
	paid on them already counts as an advance.
	"""
	if not orders:
		return {}
	settings = frappe.db.get_value(
		"Company",
		company,
		["enable_prevoius_amount", "outstanding_receivable_account", "default_advance_received_account"],
		as_dict=True,
	)
	dues = settings.outstanding_receivable_account if cint(settings.enable_prevoius_amount) else None
	received = settings.default_advance_received_account
	customers = {order.customer for order in orders}
	balances = get_balances(customers, {dues, received})
	bills = get_installment_bills(customers, company)
	years = get_years(orders)

	amounts = {}
	for order in orders:
		mine = [
			bill
			for bill in bills.get(order.customer, ())
			if bill.academic_year == years.get(order.fee_schedule)
		]
		previous = 0
		if dues:
			previous = flt(balances.get((order.customer, dues)))
			previous -= sum(flt(bill.outstanding_amount) for bill in mine if bill.debit_to == dues)
		advance = max(-flt(balances.get((order.customer, received))), 0)
		advance += sum(get_order_total(bill) - flt(bill.outstanding_amount) for bill in mine)
		net = get_order_total(order) + previous - advance
		amounts[order.name] = frappe._dict(
			previous=flt(previous, 2),
			advance=flt(advance, 2),
			net=round_based_on_smallest_currency_fraction(net, order.currency, 2),
			installment_paid=is_installment_chosen(mine),
		)
	return amounts


def get_years(orders):
	schedules = {order.fee_schedule for order in orders if order.fee_schedule}
	if not schedules:
		return {}
	filters = {"name": ["in", list(schedules)]}
	return dict(
		frappe.get_all("Fee Schedule", filters=filters, fields=["name", "academic_year"], as_list=True)
	)


def get_installment_bills(customers, company):
	"""{customer: submitted invoices and credit notes of Installment I to III}."""
	invoice, schedule = frappe.qb.DocType("Sales Invoice"), frappe.qb.DocType("Fee Schedule")
	rows = (
		frappe.qb.from_(invoice)
		.join(schedule)
		.on(schedule.name == invoice.fee_schedule)
		.select(
			invoice.name,
			invoice.customer,
			invoice.debit_to,
			invoice.is_return,
			invoice.rounded_total,
			invoice.grand_total,
			invoice.total_advance,
			invoice.outstanding_amount,
			invoice.custom_installment_type,
			schedule.academic_year,
		)
		.where(invoice.docstatus == 1)
		.where(invoice.company == company)
		.where(invoice.customer.isin(list(customers)))
		.where(invoice.custom_installment_type.isin(TERM_INSTALLMENTS))
	).run(as_dict=True)
	bills = {}
	for row in rows:
		bills.setdefault(row.customer, []).append(row)
	return bills


def get_fields(amounts):
	return {
		"custom_previous_outstanding_amount": amounts.previous,
		"custom_allocated_amount": amounts.advance,
		"custom_net_payable": amounts.net,
	}


def update_amounts(order):
	"""Before a request is made: the PDF and the text show what is kept on the order."""
	values = get_fields(get_amounts([order], order.company)[order.name])
	if any(abs(flt(order.get(field)) - value) > 0.01 for field, value in values.items()):
		order.db_set(values, update_modified=False)


def get_print_format(order):
	concession = frappe.db.exists("Discount", {"customer": order.customer})
	return "Full Year Order (Concession)" if concession else "Full Year Order"


def get_parent_addresses(order):
	return get_guardian_details(order.student).get("concatenated_emails")


def prepare_for_mail(order):
	"""Not saved: the amounts of today, and values that the texts read from an invoice but an order lacks."""
	order.update(get_fields(get_amounts([order], order.company)[order.name]))
	order.outstanding_amount = flt(order.custom_net_payable) - flt(order.custom_previous_outstanding_amount)
	order.virtual_account = frappe.db.get_value("Student", order.student, "virtual_account")
	return order


# ---------------------------------------------------------------- the order


def before_validate(doc, method=None):
	"""doc_events: Sales Order.before_validate, before ERPNext adds up. Only orders of a Fee Schedule."""
	if not doc.is_new() or not doc.get("fee_schedule"):
		return
	schedule = frappe.db.get_value(
		"Fee Schedule",
		doc.fee_schedule,
		["custom_installment_type", "custom_full_year_discount", "program"],
		as_dict=True,
	)
	if not schedule or schedule.custom_installment_type != FULL_YEAR:
		return
	doc.custom_installment_type = FULL_YEAR
	doc.program = schedule.program
	if flt(schedule.custom_full_year_discount):
		doc.apply_discount_on = "Grand Total"
		doc.additional_discount_percentage = flt(schedule.custom_full_year_discount)


def validate(doc, method=None):
	"""doc_events: Sales Order.validate, after ERPNext's own checks."""
	if not is_full_year_order(doc):
		return
	if doc.is_new():
		fetch_discount(doc)
		doc.calculate_taxes_and_totals()  # a concession changes the amount after ERPNext's calculation
		doc.set_payment_schedule()
	doc.update(get_fields(get_amounts([doc], doc.company)[doc.name]))


def stop_billing(doc, method=None):
	"""doc_events: Sales Invoice.before_validate. The installments are the bills, the order is an offer."""
	orders = {item.sales_order for item in doc.get("items") if item.get("sales_order")}
	if orders and frappe.db.exists(
		"Sales Order", {"name": ["in", list(orders)], "custom_installment_type": FULL_YEAR}
	):
		frappe.throw(
			_(
				"A Full Year order is never billed. The money paid on it is used by the invoices of "
				"Installment I, II and III."
			),
			title=_("Full Year"),
		)


# ---------------------------------------------------------------- the receipt


def get_missing(order):
	"""What the family still has to pay for the full amount, from the General Ledger: receipts count with and
	without a link to the order. Dues that came up after the parent got the amount do not count."""
	amounts = get_amounts([order], order.company)[order.name]
	previous = min(flt(order.custom_previous_outstanding_amount), amounts.previous)
	return get_order_total(order) + previous - amounts.advance


def get_given_discount(receipt):
	account = frappe.db.get_value("Company", receipt.company, "default_discount_account")
	rows = receipt.get("deductions") or ()
	return sum(flt(row.amount) for row in rows if account and row.account == account)


def get_orders_of_receipt(doc):
	if doc.payment_type != "Receive":
		return []
	names = {row.reference_name for row in doc.references if row.reference_doctype == "Sales Order"}
	orders = [frappe.get_doc("Sales Order", name) for name in sorted(names)]
	return [order for order in orders if is_full_year_order(order)]


def receipt_before_validate(doc, method=None):
	"""doc_events: Payment Entry.before_validate. Fills in the discount once, when the receipt is new, so that
	accounts can still take it out."""
	if not doc.is_new() or doc.get("deductions"):
		return
	for order in get_orders_of_receipt(doc):
		discount = flt(order.discount_amount)
		if not discount or order.custom_paid_on or get_missing(order) - flt(doc.paid_amount) > 1:
			continue
		account = frappe.db.get_value("Company", doc.company, "default_discount_account")
		if not account:
			frappe.msgprint(
				_(
					"The Full Year discount is not filled in: Default Payment Discount Account is empty in {0}."
				).format(doc.company)
			)
			continue
		doc.append(
			"deductions",
			{
				"account": account,
				"cost_center": doc.cost_center
				or order.get("cost_center")
				or frappe.get_cached_value("Company", doc.company, "cost_center"),
				"amount": discount,
			},
		)


def receipt_before_submit(doc, method=None):
	"""doc_events: Payment Entry.before_submit. The discount is for the full amount only."""
	if not get_given_discount(doc):
		return
	for order in get_orders_of_receipt(doc):
		missing = get_missing(order) - flt(doc.paid_amount)
		if not order.custom_paid_on and missing > 1:
			frappe.throw(
				_(
					"The Full Year discount is given only for the full amount. {0} is missing on {1}. "
					"Delete the discount in Payment Deductions, or wait for the rest."
				).format(fmt_money(missing, currency=order.currency), order.name),
				title=_("Full Year"),
			)


def receipt_on_submit(doc, method=None):
	"""doc_events: Payment Entry.on_submit."""
	for order in get_orders_of_receipt(doc):
		# The discount is on the ledger too by now, but it is not money of the family.
		if not order.custom_paid_on and get_missing(order) + get_given_discount(doc) <= 1:
			order.db_set("custom_paid_on", doc.posting_date)
			cancel_requests("Sales Invoice", get_first_installments(order))


def receipt_on_cancel(doc, method=None):
	"""doc_events: Payment Entry.on_cancel."""
	for order in get_orders_of_receipt(doc):
		if order.custom_paid_on and get_missing(order) > 1:
			order.db_set("custom_paid_on", None)


def prepare_receipts():
	"""Every 5 minutes: a draft receipt for each online payment of a Full Year order, for accounts to check
	and submit. A script on the site does this for invoices; it cannot read orders."""
	log, request = frappe.qb.DocType("Integration Request"), frappe.qb.DocType("Payment Request")
	order = frappe.qb.DocType("Sales Order")
	payments = (
		frappe.qb.from_(log)
		.join(request)
		.on(request.name == log.reference_docname)
		.join(order)
		.on(order.name == request.reference_name)
		.select(log.name, log.data, log.reference_docname)
		.where(log.status == "Completed")
		.where(log.custom_payment_created == 0)
		.where(log.reference_doctype == "Payment Request")
		.where(request.reference_doctype == "Sales Order")
		.where(order.custom_installment_type == FULL_YEAR)
	).run(as_dict=True)
	for payment in payments:
		frappe.db.savepoint("full_year_receipt")
		try:
			prepare_receipt(payment)
			frappe.db.set_value("Integration Request", payment.name, "custom_payment_created", 1)
		except Exception:
			frappe.db.rollback(save_point="full_year_receipt")
			report_once(payment.name)
		frappe.db.commit()


def report_once(name):
	"""The payment is tried again every 5 minutes, but one entry in the Error Log is enough."""
	known = {"reference_doctype": "Integration Request", "reference_name": name}
	if not frappe.db.exists("Error Log", known):
		frappe.log_error(title="Full Year: receipt not prepared", **known)


def prepare_receipt(payment):
	reference_no = json.loads(payment.data or "{}").get("razorpay_payment_id")
	if not reference_no:
		frappe.throw(f"No payment id in Integration Request {payment.name}")
	if frappe.db.exists("Payment Entry", {"reference_no": reference_no, "docstatus": ["<", 2]}):
		return None

	request = frappe.get_doc("Payment Request", payment.reference_docname)
	order = frappe.get_doc("Sales Order", request.reference_name)
	receipt = frappe.new_doc("Payment Entry")
	receipt.update(
		{
			"payment_type": "Receive",
			"company": request.company,
			"mode_of_payment": request.mode_of_payment,
			"party_type": "Customer",
			"party": order.customer,
			"party_name": order.customer_name,
			"paid_from": get_party_account("Customer", order.customer, order.company),
			"paid_to": request.payment_account,
			"paid_amount": request.grand_total,
			"received_amount": request.grand_total,
			"source_exchange_rate": 1,
			"target_exchange_rate": 1,
			"reference_no": reference_no,
			"reference_date": nowdate(),
			"cost_center": order.get("cost_center"),
			"remarks": _("Paid online for {0}, Payment Request {1}").format(order.name, request.name),
			"custom_remarks": 1,
			**{dimension: order.get(dimension) for dimension in get_accounting_dimensions()},
		}
	)
	series = get_series_of_last_receipt(request)
	if series:
		receipt.naming_series = series
	open_amount = get_order_total(order) - flt(order.advance_paid)
	if open_amount > 0:
		receipt.append(
			"references",
			{
				"reference_doctype": "Sales Order",
				"reference_name": order.name,
				"total_amount": get_order_total(order),
				"outstanding_amount": open_amount,
				"allocated_amount": min(open_amount, flt(request.grand_total)),
			},
		)
	receipt.insert(ignore_permissions=True)
	return receipt


def get_series_of_last_receipt(request):
	"""The number series that accounts use for online payments of this company today."""
	return frappe.db.get_value(
		"Payment Entry",
		{"company": request.company, "mode_of_payment": request.mode_of_payment, "docstatus": ["<", 2]},
		"naming_series",
		order_by="creation desc",
	)


# ---------------------------------------------------------------- one plan only


def get_same_family(order):
	"""Submitted installment invoices of the child for the year of the order."""
	year = frappe.db.get_value("Fee Schedule", order.fee_schedule, "academic_year")
	bills = get_installment_bills({order.customer}, order.company).get(order.customer, [])
	return [bill for bill in bills if bill.academic_year == year and not bill.is_return]


def get_first_installments(order):
	return [bill.name for bill in get_same_family(order) if bill.custom_installment_type == FIRST_INSTALLMENT]


def is_installment_chosen(bills):
	"""Installment I is paid, and not only by an advance that it took when it was submitted."""
	return any(
		bill.custom_installment_type == FIRST_INSTALLMENT
		and not bill.is_return
		and flt(bill.outstanding_amount) <= 1
		and get_order_total(bill) - flt(bill.total_advance) > 1
		for bill in bills
	)


def get_requests(doctype, names):
	if not names:
		return []
	return frappe.get_all(
		"Payment Request",
		filters={"reference_doctype": doctype, "reference_name": ["in", names], "docstatus": 1},
		fields=["name", "reference_name", "status", "creation", "expiry_date"],
		order_by="creation desc",
	)


def is_paid_online(requests, since=None):
	"""The parent has paid one of these links. Accounts may not have a receipt for it yet."""
	filters = {
		"reference_doctype": "Payment Request",
		"reference_docname": ["in", [request.name for request in requests]],
		"status": ["in", PAID_ONLINE],
	}
	if since:
		filters["modified"] = [">=", since]
	return bool(requests) and bool(frappe.db.exists("Integration Request", filters))


def is_paid_since(invoices, day):
	"""A receipt for the invoices from `day` on. An older plan does not count against a new link."""
	receipt, link = frappe.qb.DocType("Payment Entry"), frappe.qb.DocType("Payment Entry Reference")
	return bool(invoices) and bool(
		(
			frappe.qb.from_(link)
			.join(receipt)
			.on(receipt.name == link.parent)
			.select(receipt.name)
			.where(link.reference_doctype == "Sales Invoice")
			.where(link.reference_name.isin(invoices))
			.where(receipt.docstatus == 1)
			.where(receipt.posting_date >= getdate(day))
			.limit(1)
		).run()
	)


def has_chosen_installment(order, request):
	"""After this Full Year link was made, the family has paid Installment I."""
	bills = get_same_family(order)
	first = [bill.name for bill in bills if bill.custom_installment_type == FIRST_INSTALLMENT]
	return is_paid_online(get_requests("Sales Invoice", first), since=request.creation) or (
		is_installment_chosen(bills) and is_paid_since(first, request.creation)
	)


def get_refusal(request_name):
	"""For the payment page: why this link must not be paid any more, or None."""
	request = frappe.db.get_value(
		"Payment Request",
		request_name,
		["name", "docstatus", "reference_doctype", "reference_name", "creation"],
		as_dict=True,
	)
	if not request:
		return None
	if request.docstatus == 2:
		return _("This payment link is no longer valid.")
	if request.reference_doctype == "Sales Order":
		order = frappe.get_doc("Sales Order", request.reference_name)
		if not is_full_year_order(order):
			return None
		if order.custom_paid_on:
			return _("The Full Year fee is paid already.")
		if order.docstatus == 2 or order.status == "Closed":
			return _("The Full Year offer has ended.")
		if has_chosen_installment(order, request):
			return _("Installment I is paid already, so the Full Year offer has ended.")
	elif request.reference_doctype == "Sales Invoice":
		orders = get_orders_of_installment(request.reference_name)
		if any(order.custom_paid_on for order in orders) or is_paid_online(
			get_requests("Sales Order", [order.name for order in orders])
		):
			return _("The Full Year fee is paid already, and Installment I is part of it.")
	return None


def get_orders_of_installment(invoice):
	"""Submitted Full Year orders of the same child and year, if the invoice is Installment I."""
	bill, schedule = frappe.qb.DocType("Sales Invoice"), frappe.qb.DocType("Fee Schedule")
	order, offer = frappe.qb.DocType("Sales Order"), schedule.as_("offer")
	return (
		frappe.qb.from_(bill)
		.join(schedule)
		.on(schedule.name == bill.fee_schedule)
		.join(order)
		.on((order.customer == bill.customer) & (order.company == bill.company))
		.join(offer)
		.on((offer.name == order.fee_schedule) & (offer.academic_year == schedule.academic_year))
		.select(order.name, order.custom_paid_on)
		.where(bill.name == invoice)
		.where(bill.custom_installment_type == FIRST_INSTALLMENT)
		.where(order.docstatus == 1)
		.where(order.custom_installment_type == FULL_YEAR)
	).run(as_dict=True)


def cancel_requests(doctype, names):
	"""A link that is not needed any more. One that is paid stays, and an error never stops the receipt."""
	for request in get_requests(doctype, names):
		if request.status == "Paid" or is_paid_online([request]):
			continue
		frappe.db.savepoint("cancel_request")
		try:
			doc = frappe.get_doc("Payment Request", request.name)
			doc.flags.ignore_permissions = True
			doc.cancel()
		except Exception:
			frappe.db.rollback(save_point="cancel_request")
			frappe.log_error(
				title="Full Year: request not cancelled",
				reference_doctype="Payment Request",
				reference_name=request.name,
			)


def close_orders():
	"""Every morning: close the offers that ended, because Installment I is paid or the date is over.

	Only orders with an open request are looked at, and closing cancels it. So an order that staff open again
	for one family stays open; its new request has its own date.
	"""
	orders = frappe.get_all(
		"Sales Order",
		filters={
			"docstatus": 1,
			"custom_installment_type": FULL_YEAR,
			"custom_paid_on": ["is", "not set"],
			"status": ["not in", ["Closed", "On Hold"]],
		},
		pluck="name",
	)
	latest = {}
	for request in get_requests("Sales Order", orders):  # newest first
		latest.setdefault(request.reference_name, request)
	for name, request in latest.items():
		frappe.db.savepoint("close_order")
		try:
			close_order(frappe.get_doc("Sales Order", name), request)
		except Exception:
			frappe.db.rollback(save_point="close_order")
			frappe.log_error(
				title="Full Year: order not closed", reference_doctype="Sales Order", reference_name=name
			)
		frappe.db.commit()


def close_order(order, request):
	if has_money(order):
		return False
	if has_chosen_installment(order, request):
		reason = _("Closed: the family has paid Installment I.")
	else:
		last_day = request.expiry_date or order.delivery_date
		if not last_day or getdate(add_days(last_day, DAYS_FOR_BOOKING)) >= getdate(nowdate()):
			return False
		reason = _("Closed: not paid until {0}.").format(frappe.format(last_day, {"fieldtype": "Date"}))
	order.flags.ignore_permissions = True
	order.update_status("Closed")
	order.add_comment("Info", reason)
	cancel_requests("Sales Order", [order.name])
	return True


def has_money(order):
	"""A part has come in, a receipt is waiting, or the parent has just paid online: staff decide."""
	if flt(order.advance_paid) > 0 or is_paid_online(get_requests("Sales Order", [order.name])):
		return True
	filters = {"reference_doctype": "Sales Order", "reference_name": order.name, "docstatus": ["<", 2]}
	return bool(frappe.db.exists("Payment Entry Reference", filters))

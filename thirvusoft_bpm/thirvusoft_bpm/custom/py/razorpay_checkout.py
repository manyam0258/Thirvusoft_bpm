import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import getdate, nowdate

from thirvusoft_bpm.thirvusoft_bpm.custom.py import full_year


def get_refusal(payment_request):
	"""BILL-22: a family pays the Full Year or Installment I, never both."""
	message = full_year.get_refusal(payment_request)
	return [message, "Closed"] if message else True


def invalid_link():
	return [_("This payment link is not valid."), "Invalid"]


@frappe.whitelist(allow_guest=True)
@rate_limit(limit=30, seconds=60)
def check_expiry_date(token: str):
	"""Called by the public Razorpay checkout page before opening the payment
	window. Guest-accessible by design, so it only answers for Razorpay
	Integration Requests that belong to a Payment Request, returns a status
	message (never document data), and is rate-limited per IP.

	Returns True when the link can be paid, else [message, status].
	"""
	if not token or not isinstance(token, str):
		return invalid_link()

	request = frappe.db.get_value(
		"Integration Request",
		token,
		["status", "expiry_date", "reference_doctype", "reference_docname", "integration_request_service"],
		as_dict=True,
	)
	if (
		not request
		or request.integration_request_service != "Razorpay"
		or request.reference_doctype != "Payment Request"
		or not request.reference_docname
	):
		return invalid_link()

	if request.status == "Completed":
		return [_("Payment already made."), "Paid"]
	if request.status == "Authorized":
		return [_("Your payment has been authorized and is being processed."), "Authorized"]
	if request.status == "Failed":
		return [_("Payment failed."), "Failed"]

	if request.expiry_date and getdate(request.expiry_date) < getdate(nowdate()):
		message = None
		gateway_account = frappe.db.get_value(
			"Payment Request", request.reference_docname, "payment_gateway_account"
		)
		if gateway_account:
			message = frappe.db.get_value(
				"Payment Gateway Account", gateway_account, "default_message_for_expiry_date_remainder"
			)
		return [message or _("This payment link has expired."), "Expired"]

	return get_refusal(request.reference_docname)

"""BILL-28: the background part of a Bill Run. Payment request, link and mail of one invoice after the other.

Every invoice is saved on its own, so a failure never touches the others. The row is locked while it is worked on
and its status is read again, so two jobs at once, or a job that starts again after a stop, never make a second
request or a second mail. The mails go through the Email Queue; `sync` takes over what became of them.
"""

import time

import frappe
from frappe import _
from frappe.query_builder.functions import Count, Sum
from frappe.utils import cint, flt, now_datetime, strip_html
from frappe.utils.data import get_url_to_form
from frappe.utils.synchronization import filelock

from thirvusoft_bpm.thirvusoft_bpm.bill_runs.checks import (
	FAILED,
	HELD,
	LEFT_OUT,
	QUEUED,
	READY,
	ROW,
	RUN,
	SENT,
	evaluate,
	get_bill,
	get_gateway_account,
	get_net_payable,
)
from thirvusoft_bpm.thirvusoft_bpm.custom.py import full_year
from thirvusoft_bpm.thirvusoft_bpm.custom.py.payment_request import (
	build_payment_request,
	get_fee_print_format,
)
from thirvusoft_bpm.thirvusoft_bpm.custom.py.transactions import own_transaction, try_again

MAX_FAILURES = 10  # in a row: then something is wrong for everybody, for example no PDF can be made
MAX_SECONDS = 20 * 60  # then `sync` starts the next job, so other long jobs get their turn
COUNTS = {
	READY: "ready",
	HELD: "held",
	QUEUED: "queued",
	SENT: "sent",
	FAILED: "failed",
	LEFT_OUT: "left_out",
}


# ------------------------------------------------------------------ the job


def start(name):
	frappe.enqueue(
		send_ready,
		name=name,
		queue="long",
		timeout=MAX_SECONDS + 10 * 60,
		job_id=f"bill_run::{name}",
		deduplicate=True,
		enqueue_after_commit=True,
	)


def send_ready(name):
	run = frappe.get_doc(RUN, name)
	frappe.set_user(run.sent_by)
	stop_at = time.monotonic() + MAX_SECONDS
	rows = frappe.get_all(
		ROW, filters={"bill_run": name, "status": READY}, order_by="program, student_name, name", pluck="name"
	)
	failures = 0
	for done, row in enumerate(rows, start=1):
		# Staff can stop the run at any time.
		if not frappe.db.get_value(RUN, name, "sending") or time.monotonic() > stop_at:
			break
		failures = 0 if send_row(run, row) else failures + 1
		if failures == MAX_FAILURES:
			frappe.db.set_value(RUN, name, "sending", 0, update_modified=False)
		frappe.db.commit()
		if done % 10 == 0:
			save_counts(name)
	save_counts(name)


def save_counts(name):
	"""The form and `sync` write them too, maybe at the same moment."""

	def save():
		with own_transaction():
			refresh_run(name)

	try_again(save)


def send_row(run, name):
	"""False if it failed. After a conflict with other work, for example a request that staff make by hand at
	the same moment, it is done again."""

	def send():
		with own_transaction():
			send_invoice(run, name)

	try:
		try_again(send)
		return True
	except Exception as error:
		frappe.clear_messages()
		frappe.log_error(title=f"Bill Run {run.name}", reference_doctype=ROW, reference_name=name)
		reason = strip_html(str(error)).strip() or type(error).__name__
		frappe.db.set_value(ROW, name, {"status": FAILED, "reason": reason[:500]})
		return False


def send_invoice(run, name):
	row = frappe.get_doc(ROW, name)
	if not is_ready(run, row):
		return
	# First, because it saves the transaction (access log): nothing may be half done by then. And without the PDF
	# there must be no request.
	pdf = make_pdf(row)
	# The runs of two schools work side by side, but they take turns here: both need the next number of a request.
	with filelock("bill_run_request", timeout=60), own_transaction():
		send_request(run, name, pdf)


def send_request(run, name, pdf):
	row = frappe.get_doc(ROW, name, for_update=True)
	# Two runs can hold the same invoice: the second one waits here and then finds the request of the first.
	doctype, bill = get_bill(row)
	frappe.db.get_value(doctype, bill, "name", for_update=True)
	if not is_ready(run, row):
		return
	request = make_request(run, row)
	reached = get_reached(row)
	addresses = [address for address in row.email_to.split(", ") if address not in reached]
	if addresses:
		row.db_set({"email_queue": queue_mail(request, addresses, pdf), "status": QUEUED})
	else:
		row.db_set({"status": SENT, "sent_on": row.sent_on or now_datetime()})


def is_ready(run, row):
	if row.status == READY:
		row.db_set(evaluate(run, [row])[row.name])
	return row.status == READY


def make_pdf(row):
	doctype, name = get_bill(row)
	if doctype == "Sales Order":
		order = frappe.get_doc(doctype, name)
		full_year.update_amounts(order)
		return attach_bill(order)
	invoice = frappe.get_doc(doctype, name)
	# The PDF and the text show the amount kept on the invoice, which can be older than the last payment.
	net = get_net_payable(invoice, frappe.db.get_value("Company", row.company, "enable_prevoius_amount"))
	if abs(net - flt(invoice.custom_net_payable)) > 0.01:
		invoice.db_set("custom_net_payable", net, update_modified=False)
	return attach_bill(invoice)


def attach_bill(bill):
	return frappe.attach_print(
		bill.doctype, bill.name, file_name=bill.name, print_format=get_fee_print_format(bill), doc=bill
	)


def make_request(run, row):
	"""The submitted request with its link. Goes on with the one an earlier attempt has made."""
	request = None
	if row.payment_request:
		request = frappe.get_doc("Payment Request", row.payment_request)
		if request.docstatus == 0:  # not finished then, and its amount may be old
			row.db_set("payment_request", None)
			frappe.delete_doc("Payment Request", request.name, ignore_permissions=True)
	if not request or request.docstatus != 1:
		request = build_request(run, row)
		request.insert(ignore_permissions=True)
		row.db_set("payment_request", request.name)
	if abs(flt(request.grand_total) - flt(row.amount)) > 1:
		frappe.throw(
			_("Request {0} is for {1}, but the amount is {2} now. Cancel the request, then try again.").format(
				request.name, request.grand_total, row.amount
			)
		)

	if request.docstatus == 0:
		request.submit()
		request.make_communication_entry()
	elif request.email_to != row.email_to:
		request.db_set("email_to", row.email_to)
	if not request.payment_url:  # v15 makes the link only together with its own mail
		request.set_payment_request_url()
		if request.payment_url:
			request.db_set("payment_url", request.payment_url)
		elif row.amount > 0:
			frappe.throw(_("No payment link could be made: check the Payment Gateway Account."))
	return request


def set_flags(run, request):
	request.flags.mute_email = True
	request.flags.keep_message = True
	request.flags.ignore_permissions = True
	request.flags.gateway_charge = bool(cint(run.add_gateway_charge))


def build_request(run, row):
	"""The Payment Request of a row, not saved. Also used for the preview."""
	invoice = get_bill_to_send(row)
	request = build_payment_request(
		{"dt": invoice.doctype, "dn": invoice.name, "party_type": "Customer", "party": invoice.customer}
	)
	set_flags(run, request)
	if invoice.doctype == "Sales Order":
		net, valid_until = invoice.custom_net_payable, invoice.delivery_date
	else:
		previous_dues = frappe.db.get_value("Company", run.company, "enable_prevoius_amount")
		net, valid_until = get_net_payable(invoice, previous_dues), invoice.due_date
	subject, message = get_texts(run, row.amount)
	request.update(
		{
			"grand_total": net,  # the charge is added on insert
			"email_to": row.email_to,
			"expiry_date": run.expiry_date or valid_until,
			"mode_of_payment": "Gateway",
			"print_format": get_fee_print_format(invoice),
			"message": message,
		}
	)
	if subject:
		request.subject = frappe.render_template(subject, {"doc": invoice})
	return request


def get_bill_to_send(row):
	"""The bill with the amounts of today. Not saved, because the preview uses it too."""
	bill = frappe.get_doc(*get_bill(row))
	return full_year.prepare_for_mail(bill) if bill.doctype == "Sales Order" else bill


def get_texts(run, amount):
	"""(subject or None, message) as templates."""
	template = run.email_template if amount > 0 else run.no_payment_template
	if template:
		template = frappe.get_cached_doc("Email Template", template)
		return template.subject, template.response_html if template.use_html else template.response
	account = get_gateway_account(run.company)
	return None, account.message if amount > 0 else account.non_payment_message


# ------------------------------------------------------------------ the mail


def queue_mail(request, addresses, pdf):
	queue = frappe.sendmail(
		recipients=addresses,
		bcc=[frappe.db.get_value("Company", request.company, "default_email")],
		subject=request.subject,
		message=request.get_message(),
		attachments=[pdf],
		reference_doctype=request.doctype,
		reference_name=request.name,
	)
	if not queue:
		frappe.throw(_("The parents have unsubscribed from all mails of this site."))
	return queue.name


def get_reached(row):
	"""Addresses that an earlier mail of this row has reached."""
	if not row.email_queue:
		return []
	return frappe.get_all(
		"Email Queue Recipient", filters={"parent": row.email_queue, "status": "Sent"}, pluck="recipient"
	)


# ------------------------------------------------------------------ what became of the mails


def sync():
	"""Every 5 minutes: take over the result of the mails and go on with runs whose job has ended early."""
	for name in frappe.get_all(RUN, filters={"status": "Sending"}, pluck="name"):
		sync_run(name)
		frappe.db.commit()


def sync_run(name):
	rows = frappe.get_all(ROW, filters={"bill_run": name, "status": QUEUED}, fields=["name", "email_queue"])
	mails = {
		mail.name: mail
		for mail in frappe.get_all(
			"Email Queue",
			filters={"name": ["in", [row.email_queue for row in rows]]},
			fields=["name", "status", "error", "modified"],
		)
	}
	for row in rows:
		mail = mails.get(row.email_queue)
		if not mail:
			values = {
				"status": FAILED,
				"reason": _("The mail record was deleted, so it is not known whether the parent has the mail."),
			}
		elif mail.status == "Sent":
			values = {"status": SENT, "sent_on": mail.modified}
		elif mail.status == "Error":
			values = {"status": FAILED, "reason": get_mail_error(mail)}
		else:
			continue
		frappe.db.set_value(ROW, row.name, values)

	run = refresh_run(name)
	if run.sending:
		start(name)


def get_mail_error(mail):
	waiting = frappe.get_all(
		"Email Queue Recipient",
		filters={"parent": mail.name, "status": ["!=", "Sent"]},
		pluck="recipient",
		order_by="idx",
	)
	lines = [line.strip() for line in (mail.error or "").splitlines() if line.strip()]
	error = lines[-1] if lines else _("no details")
	refused = [address for address in waiting if address in error] if "RecipientsRefused" in error else []
	if not refused:
		return _("The mail did not go out to {0}: {1}").format(", ".join(waiting), error[:300])

	# The queue stops at the first refused address, so the ones after it have no mail either.
	text = _("The mail server refused {0}. Correct it in Guardian, then use Try Again.").format(", ".join(refused))
	others = [address for address in waiting if address not in refused]
	if others:
		text += " " + _("Not sent yet because of it: {0}.").format(", ".join(others))
	return text


def refresh_run(name):
	"""Count the rows again and set the status of the run. Tells the sender when the run is through."""
	before = frappe.db.get_value(RUN, name, ["status", "sending", "sent_by"], as_dict=True)
	row = frappe.qb.DocType(ROW)
	counts = dict.fromkeys(COUNTS.values(), 0)
	for status, number in (
		frappe.qb.from_(row).select(row.status, Count("*")).where(row.bill_run == name).groupby(row.status)
	).run():
		counts[COUNTS[status]] = number
	amount = (
		frappe.qb.from_(row)
		.select(Sum(row.amount))
		.where((row.bill_run == name) & row.status.notin((HELD, LEFT_OUT)) & (row.amount > 0))
	).run()[0][0]

	sending = 1 if before.sending and counts["ready"] else 0
	if sending or counts["queued"]:
		status = "Sending"
	elif not (counts["sent"] or counts["failed"]):
		status = "Draft"
	elif counts["ready"] or counts["held"] or counts["failed"]:
		status = "Needs Attention"
	else:
		status = "Completed"

	values = {**counts, "total": sum(counts.values()), "amount": amount or 0, "sending": sending, "status": status}
	frappe.db.set_value(RUN, name, values, update_modified=False)
	frappe.publish_realtime("bill_run_changed", doctype=RUN, docname=name, after_commit=True)
	if before.status == "Sending" and status != "Sending":
		tell_sender(name, before.sent_by, counts)
	return frappe._dict(values)


def tell_sender(name, user, counts):
	text = _("{0}: {1} sent, {2} failed, {3} held, {4} left out").format(
		name, counts["sent"], counts["failed"], counts["held"], counts["left_out"]
	)
	frappe.get_doc(
		{
			"doctype": "Notification Log",
			"for_user": user,
			"type": "Alert",
			"document_type": RUN,
			"document_name": name,
			"subject": text,
			"link": get_url_to_form(RUN, name),
		}
	).insert(ignore_permissions=True)

"""BILL-28: what staff do with a Bill Run: collect invoices, check, look at a mail, send, stop, try again."""

from itertools import groupby

import frappe
from frappe import _
from frappe.utils import cint, now_datetime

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
	get_open_requests,
	get_run_problems,
)
from thirvusoft_bpm.thirvusoft_bpm.bill_runs.sending import (
	attach_bill,
	build_request,
	get_bill_to_send,
	refresh_run,
	start,
	sync_run,
)
from thirvusoft_bpm.thirvusoft_bpm.custom.py import full_year

FULL_YEAR = "Full Year"
CHECKED_FIELDS = (
	"status",
	"reason",
	"note",
	"student",
	"student_name",
	"program",
	"company",
	"email_to",
	"amount",
)


def get_run(name, permission="write"):
	run = frappe.get_doc(RUN, name)
	run.check_permission(permission)
	return run


def get_idle_run(name):
	"""Not while it is sending: what gets ready then would go to the parents without anybody confirming it."""
	run = get_run(name)
	if cint(run.sending):
		frappe.throw(_("{0} is sending. Wait until it is through, or stop it first.").format(name))
	return run


# ------------------------------------------------------------------ collect


@frappe.whitelist(methods=["POST"])
def make_runs(invoices, doctype="Sales Invoice"):
	"""One run per company and installment type of the chosen invoices or Full Year orders."""
	invoices = frappe.parse_json(invoices)
	if doctype not in ("Sales Invoice", "Sales Order"):
		frappe.throw(_("A Bill Run sends invoices and Full Year orders only."))
	if not isinstance(invoices, list) or not invoices:
		frappe.throw(_("Choose at least one {0}.").format(_(doctype)))
	frappe.has_permission(RUN, "create", throw=True)
	for invoice in invoices:
		frappe.has_permission(doctype, "read", invoice, throw=True)

	def key(invoice):
		return invoice.company, invoice.custom_installment_type or ""

	found = frappe.get_all(
		doctype,
		filters={"name": ["in", invoices]},
		fields=["name", "company", "custom_installment_type"],
	)
	if doctype == "Sales Order" and any(order.custom_installment_type != FULL_YEAR for order in found):
		frappe.throw(_("Choose only orders with the installment type Full Year."))
	names = []
	for (company, installment_type), group in groupby(sorted(found, key=key), key=key):
		run = frappe.get_doc(
			{
				"doctype": RUN,
				"company": company,
				"installment_type": installment_type,
				**get_defaults(company, installment_type),
			}
		).insert()
		add_rows(run, [(doctype, invoice.name) for invoice in group])
		names.append(run.name)
	return names


@frappe.whitelist()
def get_defaults(company, installment_type=None):
	"""Texts of the last run of this kind. Full Year links carry no gateway charge."""
	frappe.has_permission(RUN, "create", throw=True)
	last = frappe.get_all(
		RUN,
		filters={"company": company, "installment_type": installment_type or ["in", ["", None]]},
		fields=["email_template", "no_payment_template"],
		order_by="creation desc",
		limit=1,
	)
	charge = frappe.db.get_value("Company", company, "charges_applicable")
	return {
		"add_gateway_charge": 1 if cint(charge) and installment_type != FULL_YEAR else 0,
		"email_template": last[0].email_template if last else None,
		"no_payment_template": last[0].no_payment_template if last else None,
	}


@frappe.whitelist(methods=["POST"])
def find_invoices(name):
	"""Add all student bills of the period that have no payment request. Returns how many."""
	run = get_idle_run(name)
	if not (run.from_date and run.to_date):
		frappe.throw(_("Fill in Posted From and Posted Until."))
	found = {
		doctype: frappe.get_list(doctype, filters=filters, pluck="name", order_by="name", limit_page_length=0)
		for doctype, filters in get_bill_filters(run).items()
	}
	new = []
	for doctype, bills in found.items():
		requested = get_open_requests(bills, doctype) if bills else {}
		new += [(doctype, bill) for bill in bills if bill not in requested]
	return add_rows(run, new)


def get_bill_filters(run, docstatus=1):
	"""{doctype: filters} of the student bills of the run's company, installment type and period."""
	period = ["between", [run.from_date, run.to_date]]
	filters = {
		"Sales Invoice": {
			"docstatus": docstatus,
			"is_return": 0,
			"company": run.company,
			"custom_installment_type": run.installment_type or ["in", ["", None]],
			"student": ["is", "set"],
			"posting_date": period,
		}
	}
	if run.installment_type == FULL_YEAR:
		filters["Sales Order"] = {
			"docstatus": docstatus,
			"status": ["!=", "Closed"],
			"company": run.company,
			"custom_installment_type": FULL_YEAR,
			"custom_paid_on": ["is", "not set"],
			"transaction_date": period,
		}
	return filters


def count_drafts(run):
	"""Bills of the period that nobody has submitted. The list submits many bills in the background and
	leaves out those with an error without a message: the families would get no bill."""
	if not (run.from_date and run.to_date):
		return 0
	return sum(frappe.db.count(doctype, filters) for doctype, filters in get_bill_filters(run, 0).items())


def add_rows(run, bills):
	"""Add the bills, (doctype, name), that are not in the run yet, and check them. Returns how many."""
	rows = frappe.get_all(ROW, filters={"bill_run": run.name}, fields=["sales_invoice", "sales_order"])
	there = {get_bill(row) for row in rows}
	new = [bill for bill in dict.fromkeys(bills) if bill not in there]
	for doctype, name in new:
		row = frappe.new_doc(ROW)
		row.update({"bill_run": run.name, "company": run.company, "status": READY})
		row.set(frappe.scrub(doctype), name)
		row.insert(ignore_permissions=True, ignore_links=True)
	check_run(run)
	return len(new)


# ------------------------------------------------------------------ check


def check_run(run, statuses=(READY, HELD)):
	"""Check the rows that are not through yet, and write only what has changed."""
	rows = frappe.get_all(
		ROW,
		filters={"bill_run": run.name, "status": ["in", statuses]},
		fields=["name", "sales_invoice", "sales_order", "payment_request", "send_anyway", *CHECKED_FIELDS],
	)
	result = evaluate(run, rows) if rows else {}
	for row in rows:
		changed = {field: value for field, value in result[row.name].items() if row[field] != value}
		if changed:
			frappe.db.set_value(ROW, row.name, changed)
	return refresh_run(run.name)


@frappe.whitelist(methods=["POST"])
def check_again(name):
	check_run(get_idle_run(name))


@frappe.whitelist(methods=["POST"])
def get_state(name):
	"""For the form: problems of the run, bills that are still drafts and the rows somebody has to look at."""
	run = get_run(name, "read")
	if run.status == "Sending":
		sync_run(name)
	filters = {"bill_run": name, "status": ["in", [HELD, FAILED]]}
	ready = frappe.get_all(
		ROW, filters={"bill_run": name, "status": READY, "amount": [">", 0]}, pluck="amount"
	)
	return {
		"problems": get_run_problems(run),
		"ready_amount": sum(ready),
		"drafts": count_drafts(run),
		"rows": frappe.get_all(
			ROW,
			filters=filters,
			fields=[
				"name",
				"student",
				"student_name",
				"program",
				"sales_invoice",
				"sales_order",
				"status",
				"reason",
			],
			order_by="status, program, student_name",
			limit=50,
		),
	}


# ------------------------------------------------------------------ look at a mail


@frappe.whitelist(methods=["POST"])
def preview(row):
	"""The mail as the parent gets it. Nothing is saved."""
	row = frappe.get_doc(ROW, row)
	request = get_sample(get_run(row.bill_run, "read"), row)
	return {
		"to": row.email_to,
		"subject": request.subject,
		"message": request.get_message(),
		"doctype": get_bill(row)[0],
		"bill": get_bill(row)[1],
		"print_format": request.print_format,
	}


@frappe.whitelist(methods=["POST"])
def send_test_mail(name):
	"""Mail one bill to pay and one without anything to pay to the user, with their PDFs."""
	run = get_run(name)
	stop_on_problems(run)
	address = frappe.db.get_value("User", frappe.session.user, "email")
	samples = []
	for amount in ([">", 0], ["<=", 0]):
		samples += frappe.get_all(
			ROW,
			filters={"bill_run": name, "status": ["in", [READY, QUEUED, SENT]], "amount": amount},
			order_by="program, student_name",
			limit=1,
			pluck="name",
		)
	if not samples:
		frappe.throw(_("No invoice is ready."))
	for sample in samples:
		row = frappe.get_doc(ROW, sample)
		request = get_sample(run, row)
		frappe.sendmail(
			recipients=[address],
			subject=_("[Test] {0}").format(request.subject),
			message=request.get_message(),
			attachments=[attach_bill(get_bill_to_send(row))],
		)
	return address


def get_sample(run, row):
	request = build_request(run, row)
	request.payment_url = "#"  # the link exists only once the request is submitted
	return request


# ------------------------------------------------------------------ send


@frappe.whitelist(methods=["POST"])
def send(name):
	run = get_idle_run(name)
	# Sending submits payment requests, so it needs the same right as doing that by hand.
	frappe.has_permission("Payment Request", "submit", throw=True)
	stop_on_problems(run)
	if not check_run(run).ready:
		frappe.throw(_("No invoice is ready."))
	values = {"sending": 1, "sent_by": frappe.session.user, "started_on": run.started_on or now_datetime()}
	frappe.db.set_value(RUN, name, values, update_modified=False)
	refresh_run(name)
	start(name)


def stop_on_problems(run):
	if problems := get_run_problems(run):
		frappe.throw("<br>".join(problems), title=_("The run cannot be sent yet"))


@frappe.whitelist(methods=["POST"])
def stop(name):
	"""Stop after the invoice in work. Mails that are in the queue already still go out."""
	get_run(name)
	frappe.db.set_value(RUN, name, "sending", 0, update_modified=False)
	refresh_run(name)


@frappe.whitelist(methods=["POST"])
def try_again(name):
	"""Check failed and held rows again and send those that are right now."""
	run = get_idle_run(name)
	frappe.has_permission("Payment Request", "submit", throw=True)
	check_run(run, (READY, HELD, FAILED))
	if frappe.db.get_value(RUN, name, "ready"):
		send(name)


# ------------------------------------------------------------------ single rows


@frappe.whitelist(methods=["POST"])
def leave_out(rows, reason):
	"""Rows that are not sent, with the reason. A request that exists already stays."""
	if not (reason or "").strip():
		frappe.throw(_("Say why it is left out."))
	change_rows(rows, (READY, HELD, FAILED), {"status": LEFT_OUT, "reason": reason.strip()})


@frappe.whitelist(methods=["POST"])
def send_anyway(rows):
	"""Send the amount of the invoice although the family has money that is not matched yet, or the Full Year
	although Installment I is paid."""
	filters = {"name": ["in", frappe.parse_json(rows)], "status": HELD, "sales_order": ["is", "set"]}
	orders = {
		row.sales_order: row.bill_run for row in frappe.get_all(ROW, filters, ["sales_order", "bill_run"])
	}
	change_rows(rows, (HELD,), {"send_anyway": 1})  # checks the permission and the run
	for order, run in orders.items():
		full_year.allow_after_installment(
			[order], _("Full Year allowed after Installment I: Send Anyway in {0}.").format(run)
		)


@frappe.whitelist(methods=["POST"])
def put_back(rows):
	change_rows(rows, (LEFT_OUT,), {"status": READY, "reason": None})


def change_rows(rows, statuses, values):
	found = frappe.get_all(
		ROW,
		filters={"name": ["in", frappe.parse_json(rows)], "status": ["in", statuses]},
		fields=["name", "bill_run"],
	)
	if not found:
		frappe.throw(_("The status of these invoices does not allow this."))
	get = get_run if values.get("status") == LEFT_OUT else get_idle_run
	runs = [get(name) for name in sorted({row.bill_run for row in found})]
	for row in found:
		doc = frappe.get_doc(ROW, row.name)
		doc.update(values)
		doc.save(ignore_permissions=True)  # with a version: who decided it, and when
	for run in runs:
		check_run(run)

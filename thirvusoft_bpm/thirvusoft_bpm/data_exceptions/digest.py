"""The morning run: run the checks, then send each person on the list one email about their exceptions.
The mail holds counts and amounts only, never a student, a name or the text of a row."""

from urllib.parse import urlencode

import frappe
from frappe import _
from frappe.utils import cint, date_diff, flt, fmt_money, get_datetime, get_url_to_list, now_datetime

from thirvusoft_bpm.thirvusoft_bpm.data_exceptions.register import run_checks
from thirvusoft_bpm.thirvusoft_bpm.data_exceptions.registry import AREAS

SETTINGS = "Data Exception Settings"
SEVERITY = {"High": 0, "Medium": 1, "Low": 2}


def morning_run():
	"""hooks: 06:00. Only queues the work: a cron job is stopped after 300 seconds."""
	frappe.enqueue(
		"thirvusoft_bpm.thirvusoft_bpm.data_exceptions.digest.run_and_send",
		queue="long",
		timeout=1800,
		job_id="data_exceptions_morning_run",
		deduplicate=True,
	)


def run_and_send():
	run_checks()
	send_digests()


def send_digests():
	"""One email to each person on the list who has something to hear."""
	settings = frappe.get_single(SETTINGS)
	lines = {}
	for line in settings.recipients:
		lines.setdefault(line.user, []).append(line)
	if not lines:
		return

	# Taken before the rows are read, so that a row opened while the mails are made is new the next time.
	now = now_datetime()
	since = settings.last_email_on and get_datetime(settings.last_email_on)
	rows = frappe.get_all(
		"Data Exception",
		filters={"status": "Open"},
		fields=["exception_check", "area", "edu_branch", "company", "amount", "first_found"],
	)
	checks = {
		check.name: check
		for check in frappe.get_all(
			"Data Exception Check", fields=["name", "title", "area", "severity", "enabled", "last_error"]
		)
	}
	users = frappe.get_all(
		"User", filters={"name": ["in", list(lines)], "enabled": 1}, fields=["name", "email"]
	)

	sent = failed = 0
	for user in users:
		if not user.email:
			continue
		# A failure must not stop the others, nor leave half a mail in the queue.
		frappe.db.savepoint("data_exception_mail")
		try:
			mail = get_mail(lines[user.name], rows, checks, since, now, cint(settings.reminder_days))
			if mail:
				frappe.sendmail(recipients=[user.email], template="data_exceptions", **mail)
				sent += 1
		except Exception:
			failed += 1
			frappe.db.rollback(save_point="data_exception_mail")
			frappe.clear_messages()
			frappe.log_error(
				title="Data exception email failed", reference_doctype="User", reference_name=user.name
			)

	if failed and not sent:
		return  # for example no outgoing account: what is new today is still new tomorrow
	# `modified` stays: somebody may have the settings open.
	frappe.db.set_single_value(SETTINGS, "last_email_on", now, update_modified=False)


def get_mail(lines, rows, checks, since, now, reminder_days):
	"""{subject, args} of the mail to the person with these lines; None when there is nothing to tell."""
	mine = [row for row in rows if any(line_matches(line, row) for line in lines)]
	new = [row for row in mine if not since or row.first_found > since]
	late = [row for row in mine if date_diff(now, row.first_found) > reminder_days]
	failed = []
	if any(line.area in ("All", "System") for line in lines):
		failed = sorted(check.title for check in checks.values() if check.enabled and check.last_error)

	if new:
		text = _("{0} new exception, {1} open") if len(new) == 1 else _("{0} new exceptions, {1} open")
		subject = text.format(len(new), len(mine))
	elif late and now.weekday() == 0:  # Monday
		text = (
			_("{0} exception open, {1} for more than {2} days")
			if len(mine) == 1
			else _("{0} exceptions open, {1} for more than {2} days")
		)
		subject = text.format(len(mine), len(late), reminder_days)
	elif failed:
		text = (
			_("{0} exception check could not run")
			if len(failed) == 1
			else _("{0} exception checks could not run")
		)
		subject = text.format(len(failed))
	else:
		return None

	list_url = get_url_to_list("Data Exception")
	return {
		"subject": subject,
		"args": {
			"areas": get_table(mine, new, checks, now, list_url),
			"failed": failed,
			"list_url": f"{list_url}?{urlencode({'status': 'Open'})}",
		},
	}


def line_matches(line, row):
	"""An empty School or Company, on the line or on the row, fits everything."""
	return line.area in ("All", row.area) and all(
		not wanted or not value or wanted == value
		for wanted, value in ((line.for_school, row.edu_branch), (line.for_company, row.company))
	)


def get_table(rows, new, checks, now, list_url):
	"""[(area, [line of one check])] of the open rows, High severity first within an area."""
	by_check = {}
	for row in rows:
		by_check.setdefault(row.exception_check, []).append(row)
	new_count = {}
	for row in new:
		new_count[row.exception_check] = new_count.get(row.exception_check, 0) + 1

	areas = {}
	for code in sorted(by_check, key=lambda code: (SEVERITY.get(checks[code].severity, 3), code)):
		found = by_check[code]
		amount = sum(flt(row.amount) for row in found)
		areas.setdefault(checks[code].area, []).append(
			{
				"title": checks[code].title,
				"url": f"{list_url}?{urlencode({'exception_check': code, 'status': 'Open'})}",
				"new": new_count.get(code, 0),
				"open": len(found),
				"oldest": max(date_diff(now, row.first_found) for row in found),
				"amount": fmt_money(amount, precision=2) if amount else "",
			}
		)
	return [(area, areas[area]) for area in AREAS if area in areas]

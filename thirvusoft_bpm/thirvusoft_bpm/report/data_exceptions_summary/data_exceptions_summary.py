"""RPT-01: one line per check of the exceptions register: how much is open, how old, what changed this week.
A user sees the checks of their roles, and only counts of rows they may open."""

import frappe
from frappe import _
from frappe.utils import add_days, add_to_date, date_diff, flt, now_datetime

from thirvusoft_bpm.thirvusoft_bpm.data_exceptions.register import get_user_checks
from thirvusoft_bpm.thirvusoft_bpm.data_exceptions.registry import AREAS

RECENT_DAYS = 7
STALE_HOURS = 36  # the checks run every morning: one missed run shows
SEVERITIES = ("High", "Medium", "Low")


def execute(filters=None):
	filters = frappe._dict(filters or {})
	checks = get_checks(filters)
	rows = get_rows(filters)
	data = [get_line(check, rows.get(check.name, [])) for check in checks]
	return get_columns(), data, get_message(checks), None, get_summary(data)


def get_checks(filters):
	"""The enabled checks the user may see, by area, severity and code."""
	conditions = {"enabled": 1}
	if filters.area:
		conditions["area"] = filters.area
	codes = get_user_checks(frappe.session.user)
	if codes is not None:
		conditions["name"] = ["in", codes]
	checks = frappe.get_all(
		"Data Exception Check",
		filters=conditions,
		fields=["name", "title", "area", "severity", "last_run", "last_error"],
	)
	return sorted(checks, key=lambda c: (AREAS.index(c.area), SEVERITIES.index(c.severity), c.name))


def get_rows(filters):
	"""{check: its rows}: everything open or accepted, and what closed lately. Through get_list, so the
	user's permissions apply."""
	conditions = {field: filters[field] for field in ("area", "edu_branch", "company") if filters.get(field)}
	fields = ["exception_check", "status", "first_found", "amount"]
	recent = add_days(now_datetime(), -RECENT_DAYS)
	rows = {}
	for status in (
		{"status": ["in", ["Open", "Accepted"]]},
		{"status": "Closed", "closed_on": [">=", recent]},
	):
		for row in frappe.get_list("Data Exception", filters={**conditions, **status}, fields=fields):
			rows.setdefault(row.exception_check, []).append(row)
	return rows


def get_line(check, rows):
	now = now_datetime()
	recent = add_days(now, -RECENT_DAYS)
	open_rows = [row for row in rows if row.status == "Open"]
	return {
		"area": check.area,
		"exception_check": check.name,
		"title": check.title,
		"severity": check.severity,
		"open": len(open_rows),
		"new": sum(row.first_found >= recent for row in open_rows),
		"oldest": max((date_diff(now, row.first_found) for row in open_rows), default=None),
		"amount": sum(flt(row.amount) for row in open_rows),
		"accepted": sum(row.status == "Accepted" for row in rows),
		"closed": sum(row.status == "Closed" for row in rows),
		"last_run": check.last_run,
	}


def get_message(checks):
	"""Shown above the table when the numbers cannot be trusted."""
	stale_before = add_to_date(now_datetime(), hours=-STALE_HOURS)
	messages = []
	failed = [frappe.utils.escape_html(_(check.title)) for check in checks if check.last_error]
	if failed:
		messages.append(_("These checks could not run: {0}. See Error Log.").format(", ".join(failed)))
	stale = [check for check in checks if not check.last_run or check.last_run < stale_before]
	if stale:
		messages.append(
			_("{0} of {1} checks have not run in the last {2} hours: their numbers can be old.").format(
				len(stale), len(checks), STALE_HOURS
			)
		)
	return "<br>".join(messages)


def get_summary(data):
	"""No total of the amounts: the same rupee can be in two checks."""
	total = lambda field, lines=data: sum(line[field] for line in lines)  # noqa: E731
	high = total("open", [line for line in data if line["severity"] == "High"])
	return [
		{"label": _("Open"), "value": total("open"), "datatype": "Int", "indicator": "Orange"},
		{
			"label": _("High severity open"),
			"value": high,
			"datatype": "Int",
			"indicator": "Red" if high else "Green",
		},
		{"label": _("New in 7 days"), "value": total("new"), "datatype": "Int", "indicator": "Blue"},
		{"label": _("Closed in 7 days"), "value": total("closed"), "datatype": "Int", "indicator": "Green"},
	]


def get_columns():
	def column(fieldname, label, fieldtype, width, **options):
		return {"fieldname": fieldname, "label": label, "fieldtype": fieldtype, "width": width, **options}

	return [
		column("area", _("Area"), "Data", 160),
		column("exception_check", _("Check"), "Link", 80, options="Data Exception Check"),
		column("title", _("Title"), "Data", 280),
		column("severity", _("Severity"), "Data", 90),
		column("open", _("Open"), "Int", 80),
		column("new", _("New in 7 days"), "Int", 120),
		column("oldest", _("Oldest (days)"), "Int", 120),
		column("amount", _("Amount open"), "Currency", 140),
		column("accepted", _("Accepted"), "Int", 100),
		column("closed", _("Closed in 7 days"), "Int", 130),
		column("last_run", _("Last run"), "Datetime", 170),
	]

"""The only writer of "Data Exception" rows: brings them in step with the checks, takes the staff actions
(accept, reopen, check again) and decides who sees which rows."""

import frappe
from frappe import _
from frappe.utils import cstr, flt, format_datetime, getdate, now_datetime, sanitize_html
from frappe.utils.synchronization import filelock

from thirvusoft_bpm.thirvusoft_bpm.data_exceptions import registry
from thirvusoft_bpm.thirvusoft_bpm.data_exceptions.setup import sync_checks

# What a check reports about a row, refreshed on every run.
FOUND_FIELDS = (
	"problem",
	"reference_doctype",
	"reference_name",
	"student",
	"edu_branch",
	"company",
	"amount",
	"since",
	"academic_year",
)
VALUE_FIELDS = (*FOUND_FIELDS, "student_name", "area", "severity")
NOT_ACCEPTED = {"accepted_reason": None, "accepted_by": None, "accepted_on": None, "accepted_amount": 0}


# ------------------------------------------------------------------ running the checks


def run_check(code):
	"""Run one check now. None when it is switched off; else {new, closed, open}."""
	settings = frappe.db.get_value("Data Exception Check", code, ["enabled", "days"], as_dict=True)
	check = registry.get_checks().get(code)
	if not check or not settings or not settings.enabled:
		return None
	# One run of a check at a time, or two runs would insert the same row twice.
	with filelock(f"data_exception_{code}", timeout=60):
		result = save_rows(code, check.find(settings.days))
		frappe.db.set_value(
			"Data Exception Check",
			code,
			{"last_run": now_datetime(), "open_count": result.open, "last_error": ""},
			update_modified=False,
		)
	return result


def run_checks(codes=None):
	"""Run every enabled check (or those of `codes`). A check that fails keeps its rows as they are and does
	not stop the others. Returns {code: result or None}."""
	sync_checks()
	filters = {"enabled": 1}
	if codes is not None:
		filters["name"] = ["in", codes]
	results = {}
	for code in frappe.get_all("Data Exception Check", filters=filters, pluck="name", order_by="name asc"):
		frappe.db.savepoint("data_exception_check")
		try:
			results[code] = run_check(code)
		except Exception:
			frappe.db.rollback(save_point="data_exception_check")
			frappe.clear_messages()
			frappe.log_error(f"Data Exception Check {code} failed")
			frappe.db.set_value(
				"Data Exception Check",
				code,
				"last_error",
				_("The check could not run on {0}. See Error Log.").format(format_datetime(now_datetime())),
				update_modified=False,
			)
			results[code] = None
		if not frappe.flags.in_test:
			frappe.db.commit()
	return results


def make_row_key(code, row):
	if row.key:
		return f"{code}|{row.key}"
	return "|".join([code, row.reference_doctype or "", row.reference_name or "", row.part or ""])


def save_rows(code, rows):
	"""Bring the rows of one check in step with what it found: add the new ones, follow the changed ones,
	close those no longer found. Returns {new, closed, open}."""
	now = now_datetime()
	found = {}
	for row in rows:
		found.setdefault(make_row_key(code, row), row)

	check = frappe.db.get_value("Data Exception Check", code, ["area", "severity"], as_dict=True)
	student_names = get_student_names({row.student for row in found.values() if row.student})
	existing = {
		row.row_key: row
		for row in frappe.get_all(
			"Data Exception",
			filters={"exception_check": code},
			fields=["name", "row_key", "status", "accepted_amount", *VALUE_FIELDS],
		)
	}

	new, unchanged = 0, []
	for key, row in found.items():
		values = {field: row[field] for field in FOUND_FIELDS}
		values.update(
			problem=sanitize_html(row.problem),  # as Frappe does on insert, so it compares equal later
			student_name=student_names.get(row.student),
			area=check.area,
			severity=check.severity,
		)
		old = existing.get(key)
		if not old:
			insert_row(code, key, values, now)
			new += 1
		elif old.status == "Closed":
			update_row(old.name, values, status="Open", first_seen=now, last_seen=now, closed_on=None,
				**NOT_ACCEPTED)  # fmt: skip
			add_comment(old.name, _("Found again."))
		elif old.status == "Accepted" and flt(row.amount) > flt(old.accepted_amount) + 1:
			update_row(old.name, values, status="Open", last_seen=now, **NOT_ACCEPTED)
			add_comment(
				old.name,
				_("Opened again: the amount rose from {0} to {1} after it was accepted.").format(
					f"{flt(old.accepted_amount):,.2f}", f"{flt(row.amount):,.2f}"
				),
			)
		elif any(comparable(field, old[field]) != comparable(field, values[field]) for field in VALUE_FIELDS):
			update_row(old.name, values, last_seen=now)
		else:
			unchanged.append(old.name)

	table = frappe.qb.DocType("Data Exception")
	if unchanged:
		frappe.qb.update(table).set(table.last_seen, now).where(table.name.isin(unchanged)).run()
	gone = [row.name for key, row in existing.items() if key not in found and row.status != "Closed"]
	close(gone, now)

	still_open = frappe.db.count("Data Exception", {"exception_check": code, "status": "Open"})
	return frappe._dict(new=new, closed=len(gone), open=still_open)


def comparable(field, value):
	"""One form for a value from the check and the same value read back from the database."""
	if field == "amount":
		return flt(value, 6)
	if field == "since":
		return getdate(value) if value else None
	return cstr(value)


def get_student_names(students):
	if not students:
		return {}
	rows = frappe.get_all("Student", filters={"name": ["in", list(students)]}, fields=["name", "student_name"])
	return {row.name: row.student_name for row in rows}


def insert_row(code, key, values, now):
	doc = frappe.get_doc(
		{
			"doctype": "Data Exception",
			"exception_check": code,
			"row_key": key,
			"status": "Open",
			"first_seen": now,
			"last_seen": now,
			**values,
		}
	)
	doc.flags.from_register = True
	doc.flags.ignore_links = True  # the reported record, or what it points to, may be gone
	doc.insert(ignore_permissions=True)


def update_row(name, values, **changes):
	frappe.db.set_value("Data Exception", name, {**values, **changes})


def add_comment(name, text):
	frappe.get_doc("Data Exception", name).add_comment("Info", text)


def close(names, now):
	if not names:
		return
	table = frappe.qb.DocType("Data Exception")
	(
		frappe.qb.update(table)
		.set(table.status, "Closed")
		.set(table.closed_on, now)
		.set(table.modified, now)
		.where(table.name.isin(names))
	).run()


def close_rows(code):
	"""Close the Open rows of a check that staff switched off."""
	names = frappe.get_all("Data Exception", filters={"exception_check": code, "status": "Open"}, pluck="name")
	close(names, now_datetime())


# ------------------------------------------------------------------ staff actions


@frappe.whitelist()
def accept(names, reason):
	"""Accept Open rows with a reason: they stay quiet unless the amount rises. Returns how many."""
	docs = get_rows_to_change(names)
	reason = cstr(reason).strip()
	if not reason:
		frappe.throw(_("Give a reason for accepting."))
	accepted = [doc for doc in docs if doc.status == "Open"]
	for doc in accepted:
		update_row(
			doc.name,
			{},
			status="Accepted",
			accepted_reason=reason,
			accepted_by=frappe.session.user,
			accepted_on=now_datetime(),
			accepted_amount=doc.amount,
		)
		add_comment(doc.name, _("Accepted: {0}").format(frappe.utils.escape_html(reason)))
	return len(accepted)


@frappe.whitelist()
def reopen(names):
	"""Take back an acceptance. Returns how many rows were opened again."""
	reopened = [doc for doc in get_rows_to_change(names) if doc.status == "Accepted"]
	for doc in reopened:
		update_row(doc.name, {}, status="Open", **NOT_ACCEPTED)
		add_comment(doc.name, _("Opened again."))
	return len(reopened)


@frappe.whitelist()
def check_again(name):
	"""Run the row's check now (after staff fixed the data) and return the row's new status."""
	doc = get_rows_to_change(name)[0]
	run_check(doc.exception_check)
	return frappe.db.get_value("Data Exception", doc.name, "status")


@frappe.whitelist()
def check_now():
	"""Queue a run of the checks the user handles."""
	frappe.has_permission("Data Exception", "write", throw=True)
	codes = get_user_checks(frappe.session.user)
	if codes is None:
		codes = frappe.get_all("Data Exception Check", pluck="name")
	frappe.enqueue(
		"thirvusoft_bpm.thirvusoft_bpm.data_exceptions.register.run_checks_and_notify",
		queue="long",
		job_id=f"data_exceptions::{frappe.session.user}",
		deduplicate=True,
		codes=codes,
	)


def run_checks_and_notify(codes):
	"""Background job of check_now; it runs as the user who asked."""
	run_checks(codes)
	frappe.publish_realtime("data_exceptions_checked", user=frappe.session.user)


def get_rows_to_change(names):
	"""The rows of `names` (JSON list, list or one name), after checking the user may change every one."""
	if isinstance(names, str):
		names = frappe.parse_json(names) if names.lstrip().startswith("[") else [names]
	frappe.has_permission("Data Exception", "write", throw=True)
	docs = [frappe.get_doc("Data Exception", name) for name in names]
	for doc in docs:
		doc.check_permission("write")
	return docs


# ------------------------------------------------------------------ who sees which rows


def get_user_checks(user):
	"""Codes of the checks that list one of the user's roles; None when the user sees all."""
	roles = frappe.get_roles(user)
	if user == "Administrator" or "System Manager" in roles:
		return None
	return frappe.get_all(
		"Has Role",
		filters={"parenttype": "Data Exception Check", "parentfield": "roles", "role": ["in", roles]},
		pluck="parent",
		distinct=True,
	)


def get_permission_query_conditions(user=None):
	"""hooks: permission_query_conditions of Data Exception."""
	codes = get_user_checks(user or frappe.session.user)
	if codes is None:
		return ""
	if not codes:
		return "1=0"
	escaped = ", ".join(frappe.db.escape(code) for code in codes)
	return f"`tabData Exception`.`exception_check` in ({escaped})"


def has_permission(doc, ptype=None, user=None):
	"""hooks: has_permission of Data Exception."""
	codes = get_user_checks(user or frappe.session.user)
	return codes is None or doc.exception_check in codes

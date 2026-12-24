"""RPT-01: the exceptions register (rows, statuses, who sees them), with made-up checks.

Run only on an empty test site, never on a site with production data:
    bench --site fkslive-unittest run-tests --app thirvusoft_bpm \
        --module thirvusoft_bpm.tests.test_data_exceptions
"""

from contextlib import contextmanager
from dataclasses import replace
from unittest.mock import patch

import frappe
from frappe.handler import is_valid_http_method
from frappe.tests import IntegrationTestCase as FrappeTestCase
from frappe.utils.synchronization import LockTimeoutError

from thirvusoft_bpm.thirvusoft_bpm.data_exceptions import register, registry, setup

FIRST = "_EXC1"  # handled by Accounts User
SECOND = "_EXC2"  # handled by Academics User
ACCOUNTS = "_exc_accounts@example.com"
ACADEMICS = "_exc_academics@example.com"
STUDENT = "_EXC-STU"
RECORD = "_EXC Record"


def make_row(name="_EXC-A", problem="Problem A", **kwargs):
	return registry.row("Edu Branch", name, problem, **kwargs)


class TestDataExceptions(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		registry.get_checks()  # import the real checks before any patching of the list
		for email, role in ((ACCOUNTS, "Accounts User"), (ACADEMICS, "Academics User")):
			if not frappe.db.exists("User", email):
				frappe.get_doc(
					{
						"doctype": "User",
						"email": email,
						"first_name": email.split("@")[0],
						"send_welcome_email": 0,
						"roles": [{"role": role}],
					}
				).insert()

	def setUp(self):
		frappe.db.savepoint("exc_test")
		self.found = {FIRST: [], SECOND: []}
		self.broken = set()
		fakes = {
			FIRST: self.fake(FIRST, ("Accounts User", "_EXC No Such Role"), days=3),
			SECOND: self.fake(SECOND, ("Academics User",)),
		}
		patcher = patch.dict(registry.CHECKS, fakes)
		patcher.start()
		self.addCleanup(patcher.stop)
		setup.sync_checks()

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="exc_test")
		# Error Log is a MyISAM table: the rollback keeps the rows of the failing checks.
		titles = [f"Data Exception Check {code} failed" for code in (FIRST, SECOND)]
		frappe.db.delete("Error Log", {"method": ["in", titles]})

	# ------------------------------------------------------------ helpers

	def fake(self, code, roles, days=0):
		def find(days):
			if code in self.broken:
				raise ValueError("broken check")
			return self.found[code]

		return registry.Check(
			code=code,
			title=f"Title {code}",
			area="Billing",
			severity="High",
			roles=roles,
			description="What it checks",
			how_to_fix="How to fix",
			days=days,
			find=find,
		)

	def run_first(self, *rows):
		self.found[FIRST] = list(rows)
		return register.run_check(FIRST)

	def rows(self, code=FIRST):
		return frappe.get_all(
			"Data Exception", filters={"exception_check": code}, fields=["*"], order_by="name"
		)

	def only_row(self, code=FIRST):
		rows = self.rows(code)
		self.assertEqual(len(rows), 1)
		return rows[0]

	def comments(self, name):
		return frappe.get_all(
			"Comment",
			filters={"reference_doctype": "Data Exception", "reference_name": name},
			pluck="content",
		)

	def check_value(self, code, field):
		return frappe.db.get_value("Data Exception Check", code, field)

	# ------------------------------------------------------------ setup

	def test_defaults_created_and_staff_changes_kept(self):
		doc = frappe.get_doc("Data Exception Check", FIRST)
		self.assertEqual(
			(doc.title, doc.area, doc.severity, doc.enabled, doc.days, doc.default_days),
			(f"Title {FIRST}", "Billing", "High", 1, 3, 3),
		)
		self.assertEqual([row.role for row in doc.roles], ["Accounts User"])  # missing role skipped

		doc.update({"severity": "Low", "enabled": 0, "days": 9, "title": "Old title"})
		doc.set("roles", [{"role": "Accounts Manager"}])
		doc.save()
		setup.sync_checks()

		doc.reload()
		self.assertEqual((doc.severity, doc.enabled, doc.days), ("Low", 0, 9))
		self.assertEqual([row.role for row in doc.roles], ["Accounts Manager"])
		self.assertEqual(doc.title, f"Title {FIRST}")

	def test_check_removed_from_code_is_disabled(self):
		self.run_first(make_row())
		del registry.CHECKS[FIRST]
		setup.sync_checks()
		self.assertEqual(self.check_value(FIRST, "enabled"), 0)
		self.assertEqual(self.only_row().status, "Closed")

	def test_check_needs_a_role(self):
		doc = frappe.get_doc("Data Exception Check", FIRST)
		doc.set("roles", [])
		self.assertRaises(frappe.ValidationError, doc.save)

	# ------------------------------------------------------------ rows

	def test_new_row_then_no_duplicate_and_changes_followed(self):
		frappe.get_doc(
			{"doctype": "Student", "name": STUDENT, "first_name": "_EXC", "student_name": "_EXC Student"}
		).db_insert()
		result = self.run_first(make_row(student=STUDENT, amount=100, since="2023-05-01"))
		self.assertEqual((result.new, result.closed, result.open), (1, 0, 1))
		row = self.only_row()
		self.assertRegex(row.name, r"^EXC-\d{5}$")
		self.assertEqual(frappe.get_meta("Data Exception").autoname, "EXC-.#####")
		self.assertEqual(
			(row.status, row.problem, row.area, row.severity, row.student_name, row.amount),
			("Open", "Problem A", "Billing", "High", "_EXC Student", 100),
		)
		self.assertEqual(row.row_key, f"{FIRST}|Edu Branch|_EXC-A|")
		self.assertEqual(row.first_found, row.last_found)

		result = self.run_first(make_row(problem="Changed", student=STUDENT, amount=250, since="2023-05-01"))
		self.assertEqual((result.new, result.closed, result.open), (0, 0, 1))
		again = self.only_row()
		self.assertEqual((again.name, again.problem, again.amount), (row.name, "Changed", 250))
		self.assertEqual(again.first_found, row.first_found)
		self.assertGreater(again.last_found, row.last_found)

		frappe.db.set_value("Data Exception Check", FIRST, "severity", "Low")
		self.run_first(make_row(problem="Changed", student=STUDENT, amount=250, since="2023-05-01"))
		self.assertEqual(self.only_row().severity, "Low")

		self.assertEqual(self.check_value(FIRST, "open_count"), 1)
		self.assertTrue(self.check_value(FIRST, "last_run"))
		self.assertFalse(self.check_value(FIRST, "last_error"))

	def test_default_company_is_not_filled_in(self):
		"""An exception without a company is nobody's in particular, not the default company's."""
		if not frappe.db.exists("Company", "_EXC Company"):
			frappe.get_doc(
				{"doctype": "Company", "name": "_EXC Company", "company_name": "_EXC Company"}
			).db_insert()
		frappe.db.set_default("company", "_EXC Company")
		self.assertEqual(frappe.new_doc("Data Exception").company, "_EXC Company")  # what Frappe does
		self.run_first(make_row())
		self.assertFalse(self.only_row().company)

	def test_every_field_can_be_listed(self):
		"""Frappe silently drops a field from a list when its name contains, for example, "_seen"."""
		self.run_first(make_row())
		for doctype in ("Data Exception", "Data Exception Check"):
			meta = frappe.get_meta(doctype)
			fields = [df.fieldname for df in meta.fields if df.fieldname in meta.get_valid_columns()]
			row = frappe.get_list(doctype, fields=fields, limit=1)[0]
			self.assertEqual(set(fields), set(row))

	def test_part_and_key_and_duplicates(self):
		self.run_first(
			make_row(),
			make_row(problem="Second copy is ignored"),
			make_row(part="other", problem="Another problem"),
			make_row(name="_EXC-B", key="_EXC-KEY"),
		)
		keys = {row.row_key: row.problem for row in self.rows()}
		self.assertEqual(
			keys,
			{
				f"{FIRST}|Edu Branch|_EXC-A|": "Problem A",
				f"{FIRST}|Edu Branch|_EXC-A|other": "Another problem",
				f"{FIRST}|_EXC-KEY": "Problem A",
			},
		)
		self.run_first(make_row(name="_EXC-C", key="_EXC-KEY"))  # the reference can change
		self.assertEqual(
			[row.reference_name for row in self.rows() if row.row_key == f"{FIRST}|_EXC-KEY"], ["_EXC-C"]
		)

	def test_row_closes_when_gone_and_opens_again(self):
		self.run_first(make_row())
		first = self.only_row()
		result = self.run_first()
		self.assertEqual((result.new, result.closed, result.open), (0, 1, 0))
		closed = self.only_row()
		self.assertEqual(closed.status, "Closed")
		self.assertTrue(closed.closed_on)

		result = self.run_first(make_row())
		self.assertEqual(result.open, 1)
		again = self.only_row()
		self.assertEqual((again.name, again.status, again.closed_on), (first.name, "Open", None))
		self.assertGreater(again.first_found, first.first_found)
		self.assertIn("Found again.", self.comments(again.name))

	def test_accepted_stays_reopens_on_higher_amount_and_closes_when_gone(self):
		self.run_first(make_row(amount=100))
		name = self.only_row().name
		register.accept(name, "Agreed with parent")

		self.run_first(make_row(amount=101))  # within 1 of the accepted amount
		self.assertEqual(self.only_row().status, "Accepted")

		frappe.db.set_value("Data Exception", name, "first_found", "2023-01-01")
		self.run_first(make_row(amount=150))
		row = self.only_row()
		self.assertEqual(row.first_found, row.last_found)  # new again, for the morning email
		self.assertEqual((row.status, row.accepted_by, row.accepted_reason), ("Open", None, None))
		self.assertIn(
			"Opened again: the amount rose from 100.00 to 150.00 after it was accepted.", self.comments(name)
		)

		register.accept(name, "Agreed again")
		self.run_first()
		self.assertEqual(self.only_row().status, "Closed")

	def test_failing_check_keeps_rows_and_does_not_stop_the_next(self):
		self.run_first(make_row())
		self.broken.add(FIRST)
		self.found[SECOND] = [make_row()]
		results = register.run_checks([SECOND, FIRST])

		self.assertIsNone(results[FIRST])
		self.assertEqual(results[SECOND].new, 1)
		self.assertEqual(self.only_row().status, "Open")
		self.assertEqual(self.only_row(SECOND).status, "Open")
		self.assertRegex(
			self.check_value(FIRST, "last_error"), r"^The check could not run on .+\. See Error Log\.$"
		)
		self.assertTrue(frappe.db.exists("Error Log", {"method": f"Data Exception Check {FIRST} failed"}))

		self.broken.clear()
		register.run_checks([FIRST])
		self.assertFalse(self.check_value(FIRST, "last_error"))

	def test_disabled_check_does_not_run_and_its_rows_close(self):
		self.run_first(make_row())
		doc = frappe.get_doc("Data Exception Check", FIRST)
		doc.enabled = 0
		doc.save()

		row = self.only_row()
		self.assertEqual(row.status, "Closed")
		self.assertTrue(row.closed_on)
		self.assertEqual(self.check_value(FIRST, "open_count"), 0)
		self.assertIsNone(self.run_first(make_row(name="_EXC-B")))
		self.assertNotIn(FIRST, register.run_checks([FIRST]))
		self.assertEqual(len(self.rows()), 1)

	# ------------------------------------------------------------ actions and permissions

	def test_accept_needs_a_reason_and_records_who_and_when(self):
		self.run_first(make_row(amount=40))
		name = self.only_row().name
		frappe.set_user(ACCOUNTS)
		self.assertRaises(frappe.ValidationError, register.accept, name, "  ")
		with patch.object(frappe, "get_doc", wraps=frappe.get_doc) as get_doc:
			self.assertEqual(register.accept(frappe.as_json([name]), "Known case"), 1)
		get_doc.assert_any_call("Data Exception", name, for_update=True)  # the status read is current
		self.assertEqual(self.check_value(FIRST, "open_count"), 0)
		self.assertEqual(register.accept([name], "Once more"), 0)  # only Open rows

		row = self.only_row()
		self.assertEqual(
			(row.status, row.accepted_reason, row.accepted_by, row.accepted_amount),
			("Accepted", "Known case", ACCOUNTS, 40),
		)
		self.assertTrue(row.accepted_on)
		self.assertIn("Accepted: Known case", self.comments(name))

		self.assertEqual(register.reopen(name), 1)
		self.assertEqual(self.check_value(FIRST, "open_count"), 1)
		self.assertEqual(register.reopen(name), 0)  # only Accepted rows
		row = self.only_row()
		self.assertEqual(
			(row.status, row.accepted_reason, row.accepted_by, row.accepted_on, row.accepted_amount),
			("Open", None, None, None, 0),
		)
		self.assertIn("Opened again.", self.comments(name))

	def test_check_again_returns_the_new_status(self):
		self.run_first(make_row())
		name = self.only_row().name
		self.found[FIRST] = []
		frappe.set_user(ACCOUNTS)
		self.assertEqual(register.check_again(name), "Closed")

	def test_user_without_the_role_sees_and_does_nothing(self):
		self.run_first(make_row())
		name = self.only_row().name

		frappe.set_user(ACCOUNTS)
		self.assertEqual(frappe.get_list("Data Exception", pluck="name"), [name])
		self.assertTrue(frappe.has_permission("Data Exception", "write", doc=name))

		frappe.set_user(ACADEMICS)
		self.assertEqual(frappe.get_list("Data Exception", pluck="name"), [])
		self.assertFalse(frappe.has_permission("Data Exception", "read", doc=name))
		self.assertRaises(frappe.PermissionError, register.accept, name, "No")
		self.assertRaises(frappe.PermissionError, register.reopen, name)
		self.assertRaises(frappe.PermissionError, register.check_again, name)

		frappe.set_user("Administrator")
		self.assertIn(name, frappe.get_list("Data Exception", pluck="name"))
		self.assertEqual(self.only_row().status, "Open")

	def test_open_count_of_a_check_is_for_system_managers(self):
		"""It counts rows of every area, also those the user may not see."""
		self.run_first(make_row())
		fields = ["name", "title", "open_count"]
		get = lambda: frappe.get_list("Data Exception Check", filters={"name": FIRST}, fields=fields)[0]  # noqa: E731
		self.assertEqual(get().open_count, 1)
		frappe.set_user(ACADEMICS)
		self.assertEqual(set(get()), {"name", "title"})

	def test_user_with_no_check_of_their_own_sees_nothing(self):
		self.run_first(make_row())
		frappe.db.delete("Has Role", {"parenttype": "Data Exception Check", "role": "Academics User"})
		self.assertEqual(register.get_permission_query_conditions(ACADEMICS), "1=0")

	def test_check_now_queues_only_the_users_checks(self):
		frappe.set_user(ACCOUNTS)
		with patch("frappe.enqueue") as enqueue:
			register.check_now()
		kwargs = enqueue.call_args.kwargs
		self.assertIn(FIRST, kwargs["codes"])
		self.assertNotIn(SECOND, kwargs["codes"])
		self.assertEqual((kwargs["queue"], kwargs["deduplicate"]), ("long", True))
		self.assertTrue(kwargs["job_id"])

		self.found[FIRST] = [make_row()]
		with patch("frappe.publish_realtime") as publish:
			frappe.get_attr(enqueue.call_args.args[0])(codes=[FIRST])
		publish.assert_any_call("data_exceptions_checked", user=ACCOUNTS)
		self.assertEqual(len(self.rows()), 1)

	def test_direct_save_is_refused(self):
		# The record must exist: Frappe checks links before it reaches the controller.
		frappe.get_doc({"doctype": "Edu Branch", "edu_branch": RECORD}).insert()
		self.run_first(make_row(name=RECORD))
		frappe.set_user(ACCOUNTS)
		doc = frappe.get_doc("Data Exception", self.only_row().name)
		doc.status = "Closed"
		self.assertRaisesRegex(
			frappe.ValidationError, "Exceptions are kept by the system. Use Accept or Reopen.", doc.save
		)

	def test_a_reported_record_can_be_deleted(self):
		frappe.get_doc({"doctype": "Edu Branch", "edu_branch": RECORD}).insert()
		self.run_first(make_row(name=RECORD, edu_branch=RECORD))
		frappe.delete_doc("Edu Branch", RECORD)
		self.assertFalse(frappe.db.exists("Edu Branch", RECORD))
		self.run_first(make_row(name=RECORD, edu_branch=RECORD))  # no link validation for gone records
		self.assertEqual(self.only_row().status, "Open")

	# ------------------------------------------------------------ one run at a time, odd input

	def run_outside_test_mode(self):
		"""run_check as in production, with the lock, commit and rollback recorded instead of done."""
		events = []

		@contextmanager
		def lock(*args, **kwargs):
			events.append("lock")
			try:
				yield
			finally:
				events.append("unlock")

		def find(days):
			events.append("find")
			if FIRST in self.broken:
				raise ValueError("broken check")
			return []

		registry.CHECKS[FIRST] = replace(registry.CHECKS[FIRST], find=find)
		with (
			patch.dict(frappe.flags, {"in_test": False}),
			patch.object(register, "filelock", lock),
			patch.object(frappe.db, "commit", lambda: events.append("commit")),
			patch.object(frappe.db, "rollback", lambda **kwargs: events.append("rollback")),
		):
			try:
				register.run_check(FIRST)
			except ValueError:
				events.append("raised")
		return events

	def test_a_run_reads_and_writes_in_its_own_transaction_inside_the_lock(self):
		# Committing after taking the lock gives a fresh snapshot (the rows of the run before are seen);
		# committing before releasing it lets the next run see ours.
		self.assertEqual(self.run_outside_test_mode(), ["lock", "commit", "find", "commit", "unlock"])

	def test_a_failed_run_is_rolled_back_before_the_lock_is_released(self):
		self.broken.add(FIRST)
		self.assertEqual(
			self.run_outside_test_mode(), ["lock", "commit", "find", "rollback", "unlock", "raised"]
		)

	def test_check_records_are_synced_by_one_run_at_a_time(self):
		# Two first runs would otherwise create the same Data Exception Check records at the same moment.
		events = []

		@contextmanager
		def lock(name, **kwargs):
			events.append(f"lock {name}")
			try:
				yield
			finally:
				events.append("unlock")

		with (
			patch.dict(frappe.flags, {"in_test": False}),
			patch.object(register, "filelock", lock),
			patch.object(register, "sync_checks", lambda: events.append("sync")),
			patch.object(frappe.db, "commit", lambda: events.append("commit")),
		):
			register.run_checks([])
		self.assertEqual(events, ["lock data_exception_checks", "commit", "sync", "commit", "unlock"])

	def test_check_switched_off_while_waiting_for_the_lock_adds_nothing(self):
		@contextmanager
		def lock(*args, **kwargs):
			frappe.db.set_value("Data Exception Check", FIRST, "enabled", 0)
			yield

		with patch.object(register, "filelock", lock):
			self.assertIsNone(self.run_first(make_row()))
		self.assertEqual(self.rows(), [])

	def test_amount_none_is_zero(self):
		self.run_first(make_row(amount=None))
		self.run_first(make_row(problem="Changed", amount=None))
		row = self.only_row()
		self.assertEqual((row.problem, row.amount), ("Changed", 0))

	def test_keys_differing_only_in_case_are_one_row(self):
		self.run_first(make_row(key="_EXC-Key"), make_row(key="_exc-KEY", problem="Ignored"))
		result = self.run_first(make_row(key="_exc-key"))
		self.assertEqual((result.new, result.closed, result.open), (0, 0, 1))
		self.assertEqual(self.only_row().problem, "Problem A")

	def test_accepted_row_stays_accepted_while_its_check_is_off(self):
		self.run_first(make_row(amount=10))
		register.accept(self.only_row().name, "Known case")
		doc = frappe.get_doc("Data Exception Check", FIRST)
		doc.enabled = 0
		doc.save()
		self.assertEqual(self.only_row().status, "Accepted")

		doc.enabled = 1
		doc.save()
		self.run_first(make_row(amount=10))
		self.assertEqual(self.only_row().status, "Accepted")
		self.run_first()
		self.assertEqual(self.only_row().status, "Closed")

	def test_check_again_on_a_failing_check(self):
		self.run_first(make_row())
		name = self.only_row().name
		self.broken.add(FIRST)
		frappe.set_user(ACCOUNTS)
		self.assertRaisesRegex(
			frappe.ValidationError, r"^The check could not run\. See Error Log\.$", register.check_again, name
		)
		self.assertTrue(self.check_value(FIRST, "last_error"))
		self.assertEqual(self.only_row().status, "Open")
		self.assertTrue(frappe.db.exists("Error Log", {"method": f"Data Exception Check {FIRST} failed"}))

	def test_removed_check_without_roles_is_switched_off(self):
		self.run_first(make_row())
		frappe.db.delete("Has Role", {"parenttype": "Data Exception Check", "parent": FIRST})
		del registry.CHECKS[FIRST]
		setup.sync_checks()
		self.assertEqual(self.check_value(FIRST, "enabled"), 0)
		self.assertEqual(self.check_value(FIRST, "open_count"), 0)
		self.assertEqual(self.only_row().status, "Closed")

	def test_actions_refuse_get(self):
		with patch.object(frappe.local, "request", frappe._dict(method="GET"), create=True):
			for action in (register.accept, register.reopen, register.check_again, register.check_now):
				self.assertRaises(frappe.PermissionError, is_valid_http_method, action)

	@contextmanager
	def busy_check(self, code):
		"""The lock of one check is held by another run."""
		real = register.filelock

		@contextmanager
		def lock(name, **kwargs):
			if name == f"data_exception_{code}":
				raise LockTimeoutError("busy")
			with real(name, **kwargs):
				yield

		with patch.object(register, "filelock", lock):
			yield

	def test_busy_check_is_not_a_failure(self):
		self.run_first(make_row())
		last_run = self.check_value(FIRST, "last_run")
		self.found[SECOND] = [make_row()]
		with self.busy_check(FIRST), patch.object(register, "note_failure") as note_failure:
			results = register.run_checks([FIRST, SECOND])
		note_failure.assert_not_called()
		self.assertIsNone(results[FIRST])
		self.assertEqual(results[SECOND].new, 1)
		self.assertFalse(self.check_value(FIRST, "last_error"))
		self.assertEqual(self.check_value(FIRST, "last_run"), last_run)
		self.assertEqual(self.only_row().status, "Open")

	def test_check_again_while_the_check_is_running(self):
		self.run_first(make_row())
		name = self.only_row().name
		with self.busy_check(FIRST):
			self.assertRaisesRegex(
				frappe.ValidationError,
				r"^This check is running right now\. Try again in a minute\.$",
				register.check_again,
				name,
			)
		self.assertFalse(self.check_value(FIRST, "last_error"))

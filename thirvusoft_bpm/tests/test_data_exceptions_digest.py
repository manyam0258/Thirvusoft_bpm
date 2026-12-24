"""RPT-01: the system checks (failing jobs, unsent email), the list of people and the morning email.

Run only on an empty test site, never on a site with production data:
    bench --site fkslive-unittest run-tests --app thirvusoft_bpm \
        --module thirvusoft_bpm.tests.test_data_exceptions_digest

The test site mutes email: mails are only queued, and read back from the Email Queue table.
"""

import datetime
from email import message_from_string, policy
from unittest.mock import patch

import frappe
from bs4 import BeautifulSoup
from frappe.tests import IntegrationTestCase as FrappeTestCase
from frappe.utils import add_days, add_to_date, format_datetime, formatdate, getdate, now_datetime

from thirvusoft_bpm.thirvusoft_bpm.data_exceptions import digest, registry, setup

SETTINGS = "Data Exception Settings"
ACCOUNTS = "_exc_accounts@example.com"
ACADEMICS = "_exc_academics@example.com"
SYSTEM = "_exc_system@example.com"
NOBODY = "_exc_norole@example.com"
SCHOOL = "_EXC School"
OTHER_SCHOOL = "_EXC Other School"
COMPANY = "_EXC Company"
OTHER_COMPANY = "_EXC Other Company"
JOB = "_exc.failing_job"
LOG_TEXT = "_EXC secret password in a traceback"
MONDAY = datetime.datetime(2030, 1, 7, 6, 0)
TUESDAY = datetime.datetime(2030, 1, 8, 6, 0)


class DigestCase(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		users = ((ACCOUNTS, "Accounts User"), (ACADEMICS, "Academics User"), (SYSTEM, "System Manager"))
		for email, role in (*users, (NOBODY, None)):
			if not frappe.db.exists("User", email):
				frappe.get_doc(
					{
						"doctype": "User",
						"email": email,
						"first_name": email.split("@")[0],
						"send_welcome_email": 0,
						"roles": [{"role": role}] if role else [],
					}
				).insert()

	def setUp(self):
		frappe.db.savepoint("exc_digest")
		setup.sync_checks()
		# Whatever is on the site is put back by the rollback.
		for table in ("Data Exception", "Email Queue", "Email Queue Recipient", "Scheduled Job Log"):
			frappe.db.delete(table)
		frappe.db.delete("Singles", {"doctype": SETTINGS})
		frappe.db.delete("Data Exception Recipient")
		frappe.db.set_value("Data Exception Check", {"name": ["is", "set"]}, "last_error", "")
		frappe.clear_document_cache(SETTINGS, SETTINGS)
		frappe.clear_messages()
		self.outgoing_account()

	def outgoing_account(self):
		"""Queueing needs a sender address even while email is muted. Nothing is ever sent."""
		frappe.db.set_value("Email Account", {"default_outgoing": 1}, "default_outgoing", 0)
		frappe.get_doc(
			{
				"doctype": "Email Account",
				"name": "_EXC Outgoing",
				"email_account_name": "_EXC Outgoing",
				"email_id": "_exc_sender@example.com",
				"enable_outgoing": 1,
				"default_outgoing": 1,
			}
		).db_insert()
		frappe.local.outgoing_email_account = {}  # Frappe keeps the account it found

	def tearDown(self):
		frappe.db.rollback(save_point="exc_digest")
		frappe.clear_document_cache(SETTINGS, SETTINGS)
		frappe.local.outgoing_email_account = {}
		# Error Log is a MyISAM table: the rollback keeps its rows.
		frappe.db.delete("Error Log", {"method": "Data exception email failed"})

	def a_company(self):
		"""A default is only filled in when its record exists."""
		if not frappe.db.exists("Company", COMPANY):
			frappe.get_doc({"doctype": "Company", "name": COMPANY, "company_name": COMPANY}).db_insert()
		return COMPANY

	def found(self, code):
		check = registry.get_checks()[code]
		return check.find(check.days)


class TestSystemChecks(DigestCase):
	def job(self, name=JOB, stopped=0):
		frappe.get_doc(
			{
				"doctype": "Scheduled Job Type",
				"name": name,
				"method": name,
				"frequency": "Daily",
				"stopped": stopped,
			}
		).db_insert()

	def runs(self, *statuses, job=JOB, days_ago=0):
		"""Runs of one job, a minute apart, the last one `days_ago` days and a minute ago."""
		for index, status in enumerate(statuses):
			at = add_to_date(now_datetime(), days=-days_ago, minutes=index - len(statuses))
			frappe.get_doc(
				{
					"doctype": "Scheduled Job Log",
					"name": frappe.generate_hash(),
					"scheduled_job_type": job,
					"status": status,
					"details": LOG_TEXT,
					"creation": at,
					"modified": at,
				}
			).db_insert()
		return at

	def jobs_found(self):
		return {row.reference_name: row for row in self.found("S1") if row.reference_name.startswith("_exc")}

	def test_definitions(self):
		checks = registry.get_checks()
		self.assertEqual(
			[(c.area, c.severity, c.roles, c.days) for c in (checks["S1"], checks["S2"])],
			[("System", "High", ("System Manager",), 0), ("System", "Medium", ("System Manager",), 1)],
		)
		self.assertEqual(checks["S1"].title, "Background job failing")
		self.assertEqual(checks["S2"].title, "Email not sent")

	def test_job_whose_last_run_failed_without_the_error_text(self):
		self.job()
		self.runs("Complete", "Complete", "Failed")
		row = self.jobs_found()[JOB]
		self.assertEqual(row.reference_doctype, "Scheduled Job Type")
		self.assertEqual(row.problem, "1 of 3 runs failed in the last 24 hours.")
		self.assertNotIn("password", str(row))

	def test_job_that_often_fails(self):
		self.job()
		self.runs("Failed", *["Complete"] * 9)  # exactly 10%
		self.assertEqual(self.jobs_found()[JOB].problem, "1 of 10 runs failed in the last 24 hours.")

	def test_look_alikes_of_a_failing_job(self):
		self.job("_exc.one_in_many")
		self.runs("Failed", *["Complete"] * 10, job="_exc.one_in_many")
		self.job("_exc.stopped", stopped=1)
		self.runs("Failed", job="_exc.stopped")
		self.job("_exc.weekly_fine")
		self.runs("Failed", job="_exc.weekly_fine", days_ago=13)
		self.runs("Complete", job="_exc.weekly_fine", days_ago=6)
		self.job("_exc.old_failure")
		self.runs("Failed", job="_exc.old_failure", days_ago=33)
		self.job("_exc.unfinished")
		self.runs("Complete", "Start", job="_exc.unfinished")
		self.assertEqual(self.jobs_found(), {})

	def test_weekly_job_whose_last_run_failed(self):
		self.job()
		self.runs("Complete", days_ago=13)
		at = self.runs("Failed", days_ago=6)
		self.runs("Start")  # a run that has not finished says nothing
		self.assertEqual(self.jobs_found()[JOB].problem, f"The last run, on {format_datetime(at)}, failed.")

	def email(self, name, status, days_ago, send_after=None):
		at = add_days(now_datetime(), -days_ago)
		frappe.get_doc(
			{
				"doctype": "Email Queue",
				"name": name,
				"status": status,
				"message": "_EXC subject and recipient",
				"send_after": send_after,
				"creation": at,
				"modified": at,
			}
		).db_insert()
		return getdate(at)

	def test_unsent_emails_one_row_per_day(self):
		day = self.email("_EXC-Q1", "Error", 3)
		self.email("_EXC-Q2", "Partially Sent", 3)
		self.email("_EXC-Q3", "Not Sent", 3)
		other = self.email("_EXC-Q4", "Error", 0)  # an error does not wait
		rows = {row.key: row for row in self.found("S2")}
		self.assertEqual(set(rows), {str(day), str(other)})
		row = rows[str(day)]
		self.assertEqual(
			(row.reference_doctype, row.since, row.problem),
			("Email Queue", day, f"3 emails of {formatdate(day)} were not sent."),
		)
		self.assertIn(row.reference_name, ("_EXC-Q1", "_EXC-Q2", "_EXC-Q3"))
		self.assertEqual(rows[str(other)].reference_name, "_EXC-Q4")
		self.assertEqual(rows[str(other)].problem, f"1 email of {formatdate(other)} was not sent.")

	def test_look_alikes_of_an_unsent_email(self):
		self.email("_EXC-Q1", "Sent", 3)
		self.email("_EXC-Q2", "Not Sent", 0)  # just queued
		self.email("_EXC-Q3", "Not Sent", 5, send_after=add_days(now_datetime(), 2))  # not due yet
		self.email("_EXC-Q4", "Not Sent", 5, send_after=add_to_date(now_datetime(), hours=-2))  # just due
		self.email("_EXC-Q5", "Sending", 3)
		self.email("_EXC-Q6", "Error", 31)
		self.assertEqual(self.found("S2"), [])


class TestSettings(DigestCase):
	def save(self, *lines):
		doc = frappe.get_single(SETTINGS)
		doc.set("recipients", [dict(line) for line in lines])
		doc.save()
		return doc

	def warnings(self):
		return [frappe.parse_json(message).get("message") for message in frappe.message_log]

	def test_defaults_saved_once_and_staff_settings_kept(self):
		setup.after_migrate()
		self.assertEqual(frappe.db.get_single_value(SETTINGS, "reminder_days"), 7)
		self.assertEqual(frappe.db.get_single_value(SETTINGS, "show_cards"), 1)
		doc = self.save({"user": ACCOUNTS, "area": "Billing"})
		doc.reminder_days, doc.show_cards = 3, 0
		doc.save()
		setup.after_migrate()
		doc = frappe.get_single(SETTINGS)
		self.assertEqual((doc.reminder_days, doc.show_cards, len(doc.recipients)), (3, 0, 1))

	def test_areas_of_a_line(self):
		meta = frappe.get_meta("Data Exception Recipient")
		self.assertEqual(meta.get_field("area").options.split("\n"), ["All", *registry.AREAS])
		self.assertEqual(meta.get_field("area").default, "All")

	def test_empty_school_and_company_stay_empty(self):
		"""Empty means all: Frappe must not fill in the default company of whoever adds the line."""
		frappe.db.set_default("company", self.a_company())
		line = self.save({"user": ACCOUNTS}).recipients[0]
		self.assertFalse(line.for_school or line.for_company)

	def test_only_system_manager(self):
		self.assertEqual(
			[(p.role, p.read, p.write) for p in frappe.get_meta(SETTINGS).permissions],
			[("System Manager", 1, 1)],
		)

	def test_user_must_be_enabled_and_have_an_email(self):
		frappe.db.set_value("User", ACCOUNTS, "enabled", 0)
		self.assertRaisesRegex(frappe.ValidationError, "is disabled", self.save, {"user": ACCOUNTS})
		frappe.db.set_value("User", ACADEMICS, "email", "")
		self.assertRaisesRegex(frappe.ValidationError, "has no email address", self.save, {"user": ACADEMICS})

	def test_warning_for_a_user_without_a_role_of_the_area(self):
		warning = "{0} cannot open these exceptions: none of the user's roles is on the checks of this area."
		self.save(
			{"user": ACCOUNTS, "area": "Billing"},
			{"user": ACCOUNTS, "area": "All"},
			{"user": SYSTEM, "area": "System"},
		)
		self.assertEqual(self.warnings(), [])
		self.save({"user": ACCOUNTS, "area": "Enrollment"}, {"user": NOBODY, "area": "All"})
		self.assertEqual(self.warnings(), [warning.format(ACCOUNTS), warning.format(NOBODY)])


class TestDigest(DigestCase):
	def setUp(self):
		super().setUp()
		for doctype, field, name in (
			("Edu Branch", "edu_branch", SCHOOL),
			("Edu Branch", "edu_branch", OTHER_SCHOOL),
			("Company", "company_name", COMPANY),
			("Company", "company_name", OTHER_COMPANY),
		):
			if not frappe.db.exists(doctype, name):
				frappe.get_doc({"doctype": doctype, "name": name, field: name}).db_insert()

	def people(self, *lines, last_email_on=None, **values):
		doc = frappe.get_single(SETTINGS)
		doc.set("recipients", [{"area": "All", **line} for line in lines])
		doc.update(values)
		doc.save()
		if last_email_on:
			frappe.db.set_single_value(SETTINGS, "last_email_on", last_email_on)

	def exception(self, code="B1", days_old=0, now=TUESDAY, **values):
		area, severity = frappe.db.get_value("Data Exception Check", code, ["area", "severity"])
		name = f"_EXC-{frappe.generate_hash(length=8)}"
		first_found = add_to_date(now, days=-days_old, hours=-1)
		frappe.get_doc(
			{
				"doctype": "Data Exception",
				"name": name,
				"row_key": name,
				"exception_check": code,
				"status": "Open",
				"area": area,
				"severity": severity,
				"first_found": first_found,
				"last_found": first_found,
				**values,
			}
		).db_insert()
		return name

	def send(self, now=TUESDAY):
		frappe.db.delete("Email Queue")
		frappe.db.delete("Email Queue Recipient")
		with patch.object(digest, "now_datetime", lambda: now):
			digest.send_digests()
		return self.mails()

	def mails(self):
		"""{recipient: {subject, html}} of the queued mails."""
		mails = {}
		for queued in frappe.get_all("Email Queue", fields=["name", "message"]):
			message = message_from_string(queued.message, policy=policy.default)
			recipients = frappe.get_all(
				"Email Queue Recipient", filters={"parent": queued.name}, pluck="recipient"
			)
			self.assertEqual(len(recipients), 1)
			self.assertNotIn(recipients[0], mails)
			mails[recipients[0]] = frappe._dict(
				subject=str(message["Subject"]),
				html=message.get_body(preferencelist=("html",)).get_content(),
			)
		return mails

	def table(self, html):
		"""The text of the cells of each row of the table of the mail."""
		body = BeautifulSoup(html, "html.parser").find("table", class_="exceptions")
		if not body:
			return []
		return [[cell.get_text(" ", strip=True) for cell in tr.find_all(["th", "td"])] for tr in body("tr")]

	def last_email_on(self):
		return frappe.db.get_single_value(SETTINGS, "last_email_on", cache=False)

	def test_nobody_on_the_list(self):
		self.exception()
		self.assertEqual(self.send(), {})

	def test_first_mail_with_counts_links_and_order(self):
		self.people({"user": ACCOUNTS})
		self.exception("B1", days_old=12, amount=1000)
		self.exception("B1", amount=250.5)
		self.exception("E1")
		self.exception("E3")
		self.exception("B1", status="Accepted")
		self.exception("B1", status="Closed")
		mail = self.send()[ACCOUNTS]

		self.assertEqual(mail.subject, "4 new exceptions, 4 open")
		self.assertEqual(self.last_email_on(), TUESDAY)
		checks = {
			doc.name: doc
			for doc in frappe.get_all("Data Exception Check", fields=["name", "title", "severity"])
		}
		rows = self.table(mail.html)
		self.assertEqual(rows[0], ["Check", "New", "Open", "Oldest (days)", "Amount"])
		order = sorted(("E1", "E3"), key=lambda code: (digest.SEVERITY[checks[code].severity], code))
		self.assertEqual(
			[row[0] for row in rows[1:]],
			["Enrollment", *[checks[code].title for code in order], "Billing", checks["B1"].title],
		)
		self.assertEqual(rows[-1][1:], ["2", "2", "12", "1,250.50"])

		soup = BeautifulSoup(mail.html, "html.parser")
		links = {a.get_text(strip=True): a["href"] for a in soup("a")}
		url = frappe.utils.get_url_to_list("Data Exception")
		self.assertEqual(links[checks["B1"].title], f"{url}?exception_check=B1&status=Open")
		self.assertEqual(links["Open the list"], f"{url}?status=Open")

	def test_high_severity_first(self):
		self.people({"user": ACCOUNTS})
		frappe.db.set_value("Data Exception Check", "E1", "severity", "Low")
		frappe.db.set_value("Data Exception Check", "E3", "severity", "High")
		self.exception("E1")
		self.exception("E3")
		titles = [row[0] for row in self.table(self.send()[ACCOUNTS].html)[2:]]
		title = lambda code: frappe.db.get_value("Data Exception Check", code, "title")  # noqa: E731
		self.assertEqual(titles, [title("E3"), title("E1")])

	def test_no_student_id_or_name_in_the_mail(self):
		self.people({"user": ACCOUNTS})
		self.exception(
			student="_EXC-STU-77",
			student_name="_EXC Pupil Name",
			reference_doctype="Student",
			reference_name="_EXC-STU-77",
			problem="_EXC Pupil Name owes money",
		)
		mail = self.send()[ACCOUNTS]
		for text in (mail.subject, mail.html):
			self.assertNotIn("_EXC-STU-77", text)
			self.assertNotIn("_EXC Pupil Name", text)
			self.assertNotIn("_EXC-", text)  # nor an exception's own name

	def test_nothing_new_no_mail(self):
		self.people({"user": ACCOUNTS}, last_email_on=add_days(TUESDAY, -1))
		self.exception(days_old=2)
		self.assertEqual(self.send(), {})
		self.assertEqual(self.last_email_on(), TUESDAY)

	def test_only_what_came_after_the_last_email_is_new(self):
		self.people({"user": ACCOUNTS}, last_email_on=add_days(TUESDAY, -1))
		self.exception(days_old=2)
		self.exception()
		self.assertEqual(self.send()[ACCOUNTS].subject, "1 new exception, 2 open")

	def test_monday_reminder(self):
		self.people({"user": ACCOUNTS}, last_email_on=add_days(MONDAY, -1), reminder_days=5)
		self.exception(days_old=5, now=MONDAY)  # not more than 5 days
		self.assertEqual(self.send(MONDAY), {})
		self.exception(days_old=6, now=MONDAY)
		frappe.db.set_single_value(SETTINGS, "last_email_on", add_days(MONDAY, -1))
		self.assertEqual(self.send(MONDAY)[ACCOUNTS].subject, "2 exceptions open, 1 for more than 5 days")
		frappe.db.set_single_value(SETTINGS, "last_email_on", add_days(TUESDAY, -1))
		self.assertEqual(self.send(TUESDAY), {})

	def test_monday_reminder_of_one_exception(self):
		self.people({"user": ACCOUNTS}, last_email_on=add_days(MONDAY, -1))
		self.exception(days_old=8, now=MONDAY)
		self.assertEqual(self.send(MONDAY)[ACCOUNTS].subject, "1 exception open, 1 for more than 7 days")

	def test_area_school_and_company(self):
		self.people(
			{"user": ACCOUNTS, "area": "Billing", "for_school": SCHOOL, "for_company": COMPANY},
			{"user": ACADEMICS, "area": "Enrollment"},
			{"user": SYSTEM, "area": "Billing", "for_school": OTHER_SCHOOL},
		)
		self.exception("B1", edu_branch=SCHOOL, company=COMPANY)
		self.exception("B1", edu_branch=SCHOOL, company=OTHER_COMPANY)
		self.exception("B1", edu_branch=OTHER_SCHOOL, company=COMPANY)
		self.exception("B1")  # blank on the row: everybody of the area
		self.exception("E1", edu_branch=SCHOOL)
		mails = self.send()
		self.assertEqual(
			{user: mail.subject for user, mail in mails.items()},
			{
				ACCOUNTS: "2 new exceptions, 2 open",
				ACADEMICS: "1 new exception, 1 open",
				SYSTEM: "2 new exceptions, 2 open",
			},
		)

	def test_several_lines_one_mail_and_an_exception_counts_once(self):
		self.people(
			{"user": ACCOUNTS, "area": "Billing"},
			{"user": ACCOUNTS, "area": "All", "for_school": SCHOOL},
		)
		self.exception("B1", edu_branch=SCHOOL)
		self.exception("E1", edu_branch=SCHOOL)
		self.exception("E1", edu_branch=OTHER_SCHOOL)
		mails = self.send()
		self.assertEqual(list(mails), [ACCOUNTS])
		self.assertEqual(mails[ACCOUNTS].subject, "2 new exceptions, 2 open")

	def test_failed_check_goes_to_all_and_system_only(self):
		self.people(
			{"user": ACCOUNTS, "area": "Billing"},
			{"user": ACADEMICS, "area": "All"},
			{"user": SYSTEM, "area": "System"},
			last_email_on=add_days(TUESDAY, -1),
		)
		frappe.db.set_value("Data Exception Check", "B1", "last_error", LOG_TEXT)
		title = frappe.db.get_value("Data Exception Check", "B1", "title")
		mails = self.send()
		self.assertEqual(set(mails), {ACADEMICS, SYSTEM})
		for mail in mails.values():
			self.assertEqual(mail.subject, "1 exception check could not run")
			self.assertIn(title, mail.html)
			self.assertNotIn("password", mail.html)
			self.assertEqual(self.table(mail.html), [])

		self.exception("B1", now=add_days(TUESDAY, 1))
		mails = self.send(add_days(TUESDAY, 1))
		self.assertEqual(mails[ACADEMICS].subject, "1 new exception, 1 open")
		self.assertNotIn("could not run", mails[ACCOUNTS].html)
		self.assertIn("could not run", mails[ACADEMICS].html)

		frappe.db.set_value("Data Exception Check", "B1", "enabled", 0)
		frappe.db.delete("Data Exception")
		self.assertEqual(self.send(add_days(TUESDAY, 2)), {})

	def test_disabled_user_or_no_email_gets_nothing(self):
		self.people({"user": ACCOUNTS}, {"user": ACADEMICS}, {"user": SYSTEM})
		frappe.db.set_value("User", ACCOUNTS, "enabled", 0)
		frappe.db.set_value("User", ACADEMICS, "email", "")
		self.exception()
		self.assertEqual(list(self.send()), [SYSTEM])

	def test_one_failing_mail_does_not_stop_the_others(self):
		self.people({"user": ACCOUNTS}, {"user": ACADEMICS})
		self.exception()
		sendmail = frappe.sendmail

		def fail_for_accounts(**kwargs):
			if kwargs["recipients"] == [ACCOUNTS]:
				frappe.throw("_EXC cannot queue")
			sendmail(**kwargs)

		with patch.object(frappe, "sendmail", fail_for_accounts):
			mails = self.send()
		self.assertEqual(list(mails), [ACADEMICS])
		self.assertEqual(self.last_email_on(), TUESDAY)
		self.assertEqual(frappe.db.count("Error Log", {"method": "Data exception email failed"}), 1)

	def test_no_mail_could_be_queued(self):
		"""The rows are still new the next morning."""
		self.people({"user": ACCOUNTS}, {"user": ACADEMICS}, last_email_on=add_days(TUESDAY, -1))
		self.exception()
		with patch.object(frappe, "sendmail", side_effect=frappe.OutgoingEmailError):
			self.assertEqual(self.send(), {})
		self.assertEqual(self.last_email_on(), add_days(TUESDAY, -1))
		mails = self.send()
		self.assertEqual(mails[ACCOUNTS].subject, "1 new exception, 1 open")

	def test_settings_saved_from_a_form_opened_before_the_run(self):
		self.people({"user": ACCOUNTS})
		form = frappe.get_doc(frappe.get_single(SETTINGS).as_dict())
		self.exception()
		self.assertEqual(list(self.send()), [ACCOUNTS])
		form.append("recipients", {"user": ACADEMICS, "area": "All"})
		form.save()
		self.assertEqual(self.last_email_on(), TUESDAY)
		self.assertEqual(self.send(add_days(TUESDAY, 1)), {})

	def test_morning_run_queues_one_job(self):
		with patch("frappe.enqueue") as enqueue:
			digest.morning_run()
		enqueue.assert_called_once_with(
			"thirvusoft_bpm.thirvusoft_bpm.data_exceptions.digest.run_and_send",
			queue="long",
			timeout=1800,
			job_id="data_exceptions_morning_run",
			deduplicate=True,
		)

	def test_checks_run_before_the_mails(self):
		calls = []
		with (
			patch.object(digest, "run_checks", lambda: calls.append("checks")),
			patch.object(digest, "send_digests", lambda: calls.append("mails")),
		):
			digest.run_and_send()
		self.assertEqual(calls, ["checks", "mails"])

	def test_morning_run_is_scheduled_at_six(self):
		self.assertIn(
			"thirvusoft_bpm.thirvusoft_bpm.data_exceptions.digest.morning_run",
			frappe.get_hooks("scheduler_events")["cron"]["0 6 * * *"],
		)

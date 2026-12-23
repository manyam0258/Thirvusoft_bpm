"""System checks: background jobs that fail and email that was not sent. The error text of a log or of a
queued mail is never read: logs can contain passwords, mails names."""

import frappe
from frappe import _
from frappe.utils import add_days, format_datetime, formatdate, getdate, now_datetime, nowdate

from thirvusoft_bpm.thirvusoft_bpm.data_exceptions.registry import check, row

AREA = "System"
ROLES = ("System Manager",)
JOB_DAYS = 32  # a monthly job's last run is still seen, if Log Settings keeps the logs this long
MAIL_DAYS = 30


@check(
	"S1",
	title="Background job failing",
	area=AREA,
	severity="High",
	roles=ROLES,
	description="A scheduled job whose last run failed, or that often fails.",
	how_to_fix="Open the job's log and correct the cause, for example a server that cannot be reached.",
)
def failing_jobs(days):
	now = now_datetime()
	# Only finished runs count: a started one says nothing yet.
	jobs = frappe.db.sql(
		"""
		select log.scheduled_job_type as name,
			sum(log.creation >= %(day_ago)s) as runs,
			sum(log.creation >= %(day_ago)s and log.status = 'Failed') as failed,
			max(log.creation) as last_run,
			max(case when log.status = 'Failed' then log.creation end) as last_failed
		from `tabScheduled Job Log` log
		join `tabScheduled Job Type` job on job.name = log.scheduled_job_type
		where job.stopped = 0 and log.status in ('Complete', 'Failed') and log.creation >= %(from_date)s
		group by log.scheduled_job_type
		order by log.scheduled_job_type
		""",
		{"day_ago": add_days(now, -1), "from_date": add_days(now, -JOB_DAYS)},
		as_dict=True,
	)
	rows = []
	for job in jobs:
		runs, failed = int(job.runs), int(job.failed)
		if job.last_failed != job.last_run and not (failed and failed * 10 >= runs):
			continue
		if runs:
			problem = _("{0} of {1} runs failed in the last 24 hours.").format(failed, runs)
		else:
			problem = _("The last run, on {0}, failed.").format(format_datetime(job.last_run))
		rows.append(row("Scheduled Job Type", job.name, problem))
	return rows


@check(
	"S2",
	title="Email not sent",
	area=AREA,
	severity="Medium",
	roles=ROLES,
	description="Emails that failed, or that still wait after the waiting days.",
	how_to_fix="Open the Email Queue, filter on the status Error, correct the cause and use Retry Sending.",
	days=1,
)
def unsent_emails(days):
	emails = frappe.db.sql(
		"""
		select name, creation
		from `tabEmail Queue`
		where creation >= %(from_date)s
			and (status in ('Error', 'Partially Sent')
				or (status = 'Not Sent' and coalesce(send_after, creation) < %(due_before)s))
		order by creation, name
		""",
		{"from_date": add_days(nowdate(), -MAIL_DAYS), "due_before": add_days(now_datetime(), -days)},
		as_dict=True,
	)
	by_day = {}
	for email in emails:
		by_day.setdefault(getdate(email.creation), []).append(email.name)
	return [
		row(
			"Email Queue",
			names[-1],
			(
				_("{0} email of {1} was not sent.")
				if len(names) == 1
				else _("{0} emails of {1} were not sent.")
			).format(len(names), formatdate(day)),
			key=str(day),
			since=day,
		)
		for day, names in by_day.items()
	]

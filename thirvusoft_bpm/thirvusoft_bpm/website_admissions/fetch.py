"""ADM-02: registrations from the school's website become Student Applicants.

Every registration is first stored as a Website Registration, then its applicant is created. One that cannot
become an applicant yet (no Academic Year, unknown grade) stays there with the reason, is tried again at every
run and is reported by the exceptions register. The highest stored running number says where to go on, so
nothing is lost while either side is down, and nothing comes twice.
"""

import json
from collections import Counter

import frappe
from frappe import _
from frappe.utils import flt, now_datetime, strip_html

from thirvusoft_bpm.thirvusoft_bpm.website_admissions.applicant import (
	ALREADY_THERE,
	CREATED,
	get_applicant,
	get_registered_on,
)
from thirvusoft_bpm.thirvusoft_bpm.website_admissions.utils import short
from thirvusoft_bpm.thirvusoft_bpm.website_admissions.website import WebsiteError, get_registrations

SETTINGS = "Website Admission Settings"
REGISTRATION = "Website Registration"
NEW = "New"
ATTENTION = "Needs Attention"


def run():
	"""Every 15 minutes. A failed fetch fails the job, which the exceptions register reports."""
	settings = frappe.get_single(SETTINGS)
	if settings.enabled:
		fetch(settings)


@frappe.whitelist(methods=["POST"])
def fetch_now():
	frappe.has_permission(REGISTRATION, "write", throw=True)
	if not frappe.db.get_single_value(SETTINGS, "enabled"):
		frappe.throw(_("Fetching is switched off in the Website Admission Settings."))
	frappe.enqueue(
		run_for_user, user=frappe.session.user, queue="long", job_id="website_admissions", deduplicate=True
	)


def run_for_user(user):
	try:
		message = fetch(frappe.get_single(SETTINGS))
	except WebsiteError as error:
		message = str(error)
	frappe.publish_realtime("website_registrations_fetched", {"message": message}, user=user)


@frappe.whitelist(methods=["POST"])
def try_again(name):
	frappe.get_doc(REGISTRATION, name).check_permission("write")
	frappe.has_permission("Student Applicant", "create", throw=True)
	return create_applicant(name, frappe.get_single(SETTINGS))


def fetch(settings):
	"""Store what is new, then create the applicants of all that wait. Returns the result as text."""
	schools = [line.edu_branch for line in settings.schools if line.enabled]
	error = None
	stored = 0
	try:
		for school in schools:
			stored += store_new(settings, school)
	except WebsiteError as website_error:
		error = website_error

	waiting = frappe.get_all(
		REGISTRATION,
		filters={"status": ["in", [NEW, ATTENTION]], "edu_branch": ["in", schools]},
		order_by="submission_id",
		pluck="name",
	)
	statuses = Counter()
	for name in waiting:
		statuses[create_applicant(name, settings)] += 1
		commit()

	result = _("{0} new registrations, {1} applicants created, {2} already there, {3} need attention.").format(
		stored, statuses[CREATED], statuses[ALREADY_THERE], statuses[ATTENTION]
	)
	if error:
		result = f"{error} {result}"
	frappe.db.set_single_value(
		SETTINGS, {"last_fetch_on": now_datetime(), "last_fetch_result": result}, update_modified=False
	)
	commit()
	if error:
		raise WebsiteError(result)
	return result


def store_new(settings, school):
	last = {"filters": {"edu_branch": school}, "fieldname": "submission_id", "order_by": "submission_id desc"}
	after = frappe.db.get_value(REGISTRATION, **last) or 0
	stored = 0
	more = True
	while more:
		registrations, more = get_registrations(settings, school, after)
		for data in registrations:
			stored += store(data, school)
			after = data["submissionId"]
		commit()
	return stored


def store(data, school):
	if frappe.db.exists(REGISTRATION, data["registrationNumber"]):
		return 0
	frappe.get_doc(
		{
			"doctype": REGISTRATION,
			"registration_no": data["registrationNumber"],
			"child_name": short(data.get("name")) or data["registrationNumber"],
			"edu_branch": school,
			"grade": short(data.get("grade")),
			"admission_year": data["year"],
			"registered_on": get_registered_on(data),
			"submission_id": data["submissionId"],
			"fee": flt(data.get("fee")),
			"payment_id": data.get("razorpayPaymentId"),
			"heard_about_us": short(data.get("source")),
			"comments": data.get("comments"),
			"answers": "\n".join(
				f"{each['question']}: {each['answer']}" for each in data.get("answers") or []
			),
			"status": NEW,
			"website_data": json.dumps(data),
		}
	).insert(ignore_permissions=True, ignore_if_duplicate=True)
	return 1


def create_applicant(name, settings):
	"""The applicant of one stored registration: all of it or nothing. Returns the new status."""
	registration = frappe.get_doc(REGISTRATION, name, for_update=True)
	if registration.status not in (NEW, ATTENTION):
		return registration.status  # another run was faster

	frappe.db.savepoint("website_registration")
	try:
		school = next((line for line in settings.schools if line.edu_branch == registration.edu_branch), None)
		if not school:
			frappe.throw(_("School {0} is not in the settings.").format(registration.edu_branch))
		status, applicant = get_applicant(json.loads(registration.website_data), school, settings)
	except (frappe.QueryDeadlockError, frappe.QueryTimeoutError):
		raise  # the database undid everything; the next run tries again
	except Exception as error:
		frappe.db.rollback(save_point="website_registration")
		message = get_reason(error)
		if message != registration.message and not isinstance(error, frappe.ValidationError):
			frappe.log_error(
				title="Website registration failed",
				message=frappe.get_traceback(),
				reference_doctype=REGISTRATION,
				reference_name=name,
			)
		registration.db_set({"status": ATTENTION, "message": message})
		return ATTENTION

	# The applicant has the family's data now; no second copy is kept.
	registration.db_set(
		{"status": status, "student_applicant": applicant, "message": None, "website_data": None}
	)
	return status


def get_reason(error):
	frappe.clear_messages()  # the reason is on the registration; it is not a message to whoever is logged in
	if isinstance(error, frappe.ValidationError) and str(error):
		return strip_html(str(error))
	return _("Unexpected error. See the Error Log.")


def commit():
	"""Each registration on its own: a later failure must not undo the earlier ones."""
	if not frappe.flags.in_test:
		frappe.db.commit()  # nosemgrep

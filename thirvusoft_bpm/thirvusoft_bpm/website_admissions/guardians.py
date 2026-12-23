"""ADM-02: the parents of a website registration as rows of the applicant's guardian table.

Education copies that table to the Student. A parent who is a Guardian already is linked and never changed, so
brothers and sisters share their parents: the same name, and an email or a mobile in common.
"""

import re

import frappe

from thirvusoft_bpm.thirvusoft_bpm.website_admissions.utils import short

PARENTS = {"Father": "fathers", "Mother": "mothers"}
FIELDS = {
	"guardian_name": "Name",
	"email_address": "EmailAddress",
	"mobile_number": "MobileNumber",
	"occupation": "Occupation",
	"education": "Qualification",
}
TITLES = {"mr", "mrs", "ms", "dr"}


def get_guardians(data):
	rows = []
	for relation, prefix in PARENTS.items():
		parent = {field: short(data.get(prefix + name)) for field, name in FIELDS.items()}
		if parent["guardian_name"]:
			taken = [row["guardian"] for row in rows]
			guardian = find_guardian(parent, relation, taken) or create_guardian(parent)
			rows.append({"guardian": guardian, "relation": relation})
	return rows


def create_guardian(parent):
	# A missing email must not hold up the registration; staff add it on the Guardian.
	return frappe.get_doc({"doctype": "Guardian", **parent}).insert(
		ignore_permissions=True, ignore_mandatory=True
	).name


def find_guardian(parent, relation, taken=()):
	"""The Guardian this parent is already: one with a student first, then the oldest."""
	words = name_words(parent["guardian_name"])
	if not words:
		return None
	guardians = frappe.get_all(
		"Guardian",
		or_filters=[["guardian_name", "like", f"%{word}%"] for word in sorted(words)],
		fields=[
			"name",
			"guardian_name",
			"email_address",
			"alternative_email",
			"mobile_number",
			"alternate_number",
		],
		order_by="creation",
	)
	found = [
		guardian.name
		for guardian in guardians
		if guardian.name not in taken
		and is_same_name(words, name_words(guardian.guardian_name))
		and contacts(parent) & contacts(guardian)
		and not is_other_parent(guardian.name, relation)
	]
	with_student = (name for name in found if is_linked(name, parenttype="Student"))
	return next(with_student, found[0] if found else None)


def name_words(name):
	return set(re.findall(r"[^\W\d_]+", (name or "").lower())) - TITLES


def is_same_name(one, other):
	""" "Ravi" and "Mr. Ravi Kumar" are the same name; "Ravi Kumar" and "Priya Kumar" are not."""
	return bool(one and other) and (one <= other or other <= one)


def contacts(guardian):
	emails = {(guardian.get(field) or "").strip().lower() for field in ("email_address", "alternative_email")}
	phones = {
		re.sub(r"\D", "", guardian.get(field) or "")[-10:] for field in ("mobile_number", "alternate_number")
	}
	return {email for email in emails if email} | {phone for phone in phones if len(phone) == 10}


def is_other_parent(guardian, relation):
	"""Parents often share an email: "Kumar" is not "Priya Kumar" who is a mother already."""
	other = next(each for each in PARENTS if each != relation)
	return is_linked(guardian, relation=other) and not is_linked(guardian, relation=relation)


def is_linked(guardian, **filters):
	return bool(frappe.db.exists("Student Guardian", {"guardian": guardian, **filters}))

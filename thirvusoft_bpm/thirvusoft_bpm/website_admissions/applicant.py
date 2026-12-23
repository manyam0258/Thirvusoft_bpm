"""ADM-02: a Student Applicant and its Customer from one registration on the school's website."""

import re
import textwrap

import frappe
from frappe import _
from frappe.utils import convert_utc_to_system_timezone, flt, get_datetime
from frappe.utils.nestedset import get_root_of

CREATED = "Created"
ALREADY_THERE = "Already There"
CUSTOMER_GROUP = "Student Applicant"
LINE = 140  # characters in a Data field
ROMAN = ("", "i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x", "xi", "xii")
PARENT_FIELDS = {
	"name": "Name",
	"email": "EmailAddress",
	"mobile": "MobileNumber",
	"occupation": "Occupation",
	"qualification": "Qualification",
}


def parse_number(text):
	"""("ABC", 2028, 42) for "ABC-2028-042", also as staff typed it: "ABC - 2028 - 42"."""
	match = re.fullmatch(r"\s*([A-Za-z]+)\s*-\s*(\d{4})\s*-\s*(\d+)\s*", text or "")
	return match and (match[1].upper(), int(match[2]), int(match[3]))


def get_applicant(data, school, settings):
	"""(status, name) of the applicant of a registration: the one staff already typed in, or a new one."""
	existing = find_applicant(data["registrationNumber"])
	if existing:
		return ALREADY_THERE, existing
	return CREATED, create_applicant(data, school, settings).name


def find_applicant(registration_no):
	number = parse_number(registration_no)
	applicants = frappe.get_all(
		"Student Applicant",
		filters={"custom_registration_no": ["like", f"%{number[1]}%"]},
		fields=["name", "custom_registration_no"],
		order_by="creation",
	)
	return next((a.name for a in applicants if parse_number(a.custom_registration_no) == number), None)


def create_applicant(data, school, settings):
	if not data.get("name"):
		frappe.throw(_("The registration has no child's name."))
	applicant = frappe.new_doc("Student Applicant")
	applicant.update(
		{
			"naming_series": settings.applicant_series.replace("{year}", str(data["year"])),
			"first_name": short(data["name"]),  # the website asks for one name, as staff type it here
			"custom_registration_no": data["registrationNumber"],
			"custom_edu_branch": school.edu_branch,
			"custom_company": school.company,
			"application_status": "Applied",
			"program": find_program(data.get("grade")),
			"academic_year": find_academic_year(data["year"]),
			"date_of_birth": data.get("dob"),
			"gender": frappe.db.exists("Gender", data.get("gender") or "") or None,
			"custom_registration_fee": flt(data.get("fee")),
			"custom_registration_payment_id": data.get("razorpayPaymentId"),
			"custom_heard_about_us": short(data.get("source")),
			"custom_parent_comments": data.get("comments"),
			"custom_website_answers": "\n".join(
				f"{each['question']}: {each['answer']}" for each in data.get("answers") or []
			),
		}
	)
	applicant.custom_registered_on = get_registered_on(data)
	if applicant.custom_registered_on:
		applicant.application_date = applicant.custom_registered_on.date()
	for parent in ("father", "mother"):
		for field, website_field in PARENT_FIELDS.items():
			applicant.set(f"custom_{parent}_{field}", short(data.get(f"{parent}s{website_field}")))
	applicant.insert(ignore_permissions=True)

	ensure_customer(applicant)
	add_address(applicant, data.get("address"))
	return applicant


def ensure_customer(applicant):
	"""The Customer with the applicant's ID. The Server Script "customer creation" makes it where it is
	switched on; this makes the same one where it is not."""
	customer = frappe.db.get_value("Customer", {"custom_student_applicant": applicant.name})
	if not customer:
		doc = frappe.new_doc("Customer")
		doc.update(
			{
				"name": applicant.name,
				"customer_name": applicant.title,
				"customer_type": "Individual",
				"customer_group": CUSTOMER_GROUP,
				"territory": get_root_of("Territory"),
				"gender": applicant.gender,
				"custom_student_applicant": applicant.name,
			}
		)
		customer = doc.insert(ignore_permissions=True).name
	if customer != applicant.name:
		frappe.throw(_("Customer {0} does not have the applicant's ID {1}.").format(customer, applicant.name))
	if applicant.custom_customer != customer:
		applicant.db_set({"custom_customer": customer, "custom_customer_group": CUSTOMER_GROUP})


def add_address(applicant, address):
	"""After the insert on purpose: the Server Script would make an Address of it, which needs a city, and the
	website has the address as one text."""
	address = " ".join((address or "").split())
	if not address:
		return
	lines = textwrap.wrap(address, LINE)
	applicant.address_line_1 = lines[0]
	applicant.address_line_2 = lines[1] if len(lines) > 1 else None
	applicant.save(ignore_permissions=True)
	if len(lines) > 2:
		applicant.add_comment("Comment", _("Full address: {0}").format(frappe.utils.escape_html(address)))


def find_program(grade):
	"""The Program with the same name, however it is written: "Pre-kg" is "PRE KG", "Grade 1" "GRADE I"."""
	wanted = simplify(grade)
	programs = [name for name in frappe.get_all("Program", pluck="name") if simplify(name) == wanted]
	if not wanted or len(programs) != 1:
		frappe.throw(_("No Program matches the website's grade {0}.").format(grade))
	return programs[0]


def simplify(name):
	parts = re.findall(r"[a-z]+|\d+", (name or "").lower())
	return "".join(ROMAN[int(p)] if p.isdigit() and int(p) < len(ROMAN) else p for p in parts)


def find_academic_year(year):
	if not frappe.db.exists("Academic Year", str(year)):
		frappe.throw(_("Academic Year {0} does not exist. Create it first.").format(year))
	return str(year)


def get_registered_on(data):
	"""When the fee was paid, or the date of a registration without a fee. The website sends UTC."""
	sent = data.get("paidAt") or data.get("date")
	if not sent:
		return None
	moment = get_datetime(sent.replace("Z", "+00:00"))
	return convert_utc_to_system_timezone(moment.replace(tzinfo=None)).replace(tzinfo=None, microsecond=0)


def short(value):
	return " ".join(str(value or "").split())[:LINE]

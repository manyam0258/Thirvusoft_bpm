"""ADM-01: Admit, one step from an approved applicant to a student.

The next admission number of the school -> the applicant's Customer gets it as its ID, with all its entries ->
Student with the parents -> Program Enrollment as a draft. These are the normal documents of Education and
ERPNext, so their own rules and permissions apply. Nothing is committed here: it is all or nothing.
"""

import frappe
from frappe import _
from frappe.model import table_fields
from frappe.model.mapper import get_mapped_doc
from frappe.query_builder.functions import Max
from frappe.utils import cint

from thirvusoft_bpm.thirvusoft_bpm.custom.py.guardian import update_student_table
from thirvusoft_bpm.thirvusoft_bpm.website_admissions.applicant import ensure_customer
from thirvusoft_bpm.thirvusoft_bpm.website_admissions.utils import fill_number

SETTINGS = "Website Admission Settings"
APPLICANT = "Student Applicant"
# Asked for separately in the dialog, or decided here.
NOT_ASKED = ("admission", "joining_date")


@frappe.whitelist()
def get_schools():
	"""The schools with the button Admit, for a user who may create students."""
	if not frappe.has_permission("Student", "create"):
		return []
	return [line.edu_branch for line in frappe.get_single(SETTINGS).schools if line.admit]


@frappe.whitelist()
def get_details(applicant, school):
	"""What the dialog shows. Nothing is reserved yet: admit() takes the number."""
	doc = frappe.get_doc(APPLICANT, applicant)
	doc.check_permission("write")
	line = get_school(school)
	number = get_next_number(school)
	student = map_student(doc, line, number)
	return {
		"number": number,
		"student": get_student_id(school, number),
		"academic_year": doc.academic_year,
		"has_guardians": bool(doc.guardians),
		"problems": find_problems(doc, school, number),
		"fields": [
			{
				"fieldname": field.fieldname,
				"label": _(field.label),
				"fieldtype": field.fieldtype,
				"options": field.options,
				"default": student.get(field.fieldname),
				"reqd": 1,
			}
			for field in get_asked_fields()
		],
	}


@frappe.whitelist(methods=["POST"])
def admit(applicant, school, number, values):
	try:
		return make_student(applicant, school, number, frappe._dict(frappe.parse_json(values)))
	except (frappe.QueryDeadlockError, frappe.QueryTimeoutError):
		# The database let the other one go first. The failed request is undone as a whole.
		frappe.throw(_("Someone else is admitting at this moment. Nothing was saved. Open Admit again."))


def make_student(applicant, school, number, values):
	doc = frappe.get_doc(APPLICANT, applicant)
	doc.check_permission("write")
	line = get_school(school)
	# One at a time, until the end of the request: two people never get the same number. For all schools
	# together, because the rename of a customer goes through the applicants of every school.
	frappe.qb.from_("Edu Branch").select("name").for_update().run()
	# As it is now: a second click on the same applicant has waited above.
	doc.application_status = frappe.db.get_value(APPLICANT, applicant, "application_status", for_update=True)
	next_number = get_next_number(school, for_update=True)
	if problems := find_problems(doc, school, next_number):
		frappe.throw(problems, title=_("Not Ready to Admit"), as_list=True)
	if cint(number) != next_number:
		frappe.throw(
			_("Number {0} was given to another child meanwhile. Open Admit again to use {1}.").format(
				number, next_number
			)
		)

	admission = frappe.get_doc(
		{"doctype": "Admission", "edu_branch": school, "series_number": next_number}
	).insert()
	customer = rename_customer(doc, admission.name)
	student = create_student(doc, line, admission, customer, values)
	enrollment = frappe.get_doc(
		{
			"doctype": "Program Enrollment",
			"student": student.name,
			"student_name": student.student_name,
			"student_category": doc.student_category,
			"program": values.grade_joined or doc.program,
			"academic_year": values.academic_year or doc.academic_year,
			"enrollment_date": student.joining_date,
		}
	).insert()
	doc.db_set(
		{
			"custom_edu_branch": school,
			"custom_company": doc.custom_company or line.company,
			"custom_customer_group": frappe.db.get_value("Customer", customer, "customer_group"),
		}
	)
	return {"student": student.name, "enrollment": enrollment.name}


def get_school(school):
	for line in frappe.get_single(SETTINGS).schools:
		if line.edu_branch == school and line.admit:
			return line
	frappe.throw(_("Admit is not switched on for the school {0}.").format(school))


def get_next_number(school, for_update=False):
	"""One more than the highest number of the school; numbers from before this ERP do not count."""
	admission = frappe.qb.DocType("Admission")
	query = (
		frappe.qb.from_(admission)
		.select(Max(admission.series_number))
		.where((admission.edu_branch == school) & (admission.pre_admission == 0))
	)
	if for_update:  # also reads what others saved after this request began
		query = query.for_update()
	return cint(query.run()[0][0]) + 1


def get_student_id(school, number):
	return f"{school} - {number}"  # as Admission names itself


def get_customers(applicant):
	return frappe.get_all("Customer", filters={"custom_student_applicant": applicant.name}, pluck="name")


def find_problems(applicant, school, number):
	"""What must be corrected first, in words for staff."""
	problems = []
	if applicant.application_status != "Approved":
		problems.append(_("The applicant is {0}, not Approved.").format(_(applicant.application_status)))
	if student := frappe.db.exists("Student", {"student_applicant": applicant.name}):
		problems.append(_("Student {0} exists already for this applicant.").format(student))

	student_id = get_student_id(school, number)
	for doctype in ("Admission", "Student", "Customer"):
		if frappe.db.exists(doctype, student_id):
			problems.append(
				_("{0} {1} exists already. Check whose it is first.").format(
					_(doctype), student_id
				)
			)

	customers = get_customers(applicant)
	if len(customers) > 1:
		problems.append(_("The applicant has several customers: {0}").format(", ".join(customers)))
	elif customers and (student := frappe.db.exists("Student", {"customer": customers[0]})):
		problems.append(_("Customer {0} belongs to student {1}.").format(customers[0], student))

	# Saving a Student saves its Guardians too, and that stops at an empty mandatory field.
	mandatory = [field for field in frappe.get_meta("Guardian").fields if field.reqd]
	for row in applicant.guardians:
		guardian = frappe.get_doc("Guardian", row.guardian)
		missing = [_(field.label) for field in mandatory if not guardian.get(field.fieldname)]
		if missing:
			problems.append(
				_("Guardian {0} ({1}) needs: {2}").format(
					guardian.guardian_name, guardian.name, ", ".join(missing)
				)
			)
	return problems


def get_asked_fields():
	"""The mandatory fields of Student, whatever they are on this site."""
	return [
		field
		for field in frappe.get_meta("Student").fields
		if field.reqd
		and not field.hidden
		and field.fieldtype not in table_fields
		and field.fieldname not in NOT_ASKED
	]


def map_student(applicant, line, number):
	"""Like Education's own Enroll: equal fields, guardians and siblings are copied. Plus what is ours."""
	student = get_mapped_doc(
		APPLICANT,
		applicant.name,
		{APPLICANT: {"doctype": "Student", "field_map": {"name": "student_applicant"}}},
	)
	student.update(
		{
			"edu_branch": line.edu_branch,
			"registration_no": applicant.custom_registration_no,
			"grade_joined": applicant.program,
			"student_email_id": applicant.student_email_id or fill_number(line.student_email, number),
			"virtual_account": fill_number(line.virtual_account, number),
		}
	)
	return student


def rename_customer(applicant, student_id):
	"""The applicant's Customer gets the student's ID. Its invoices and payments stay with it."""
	if not get_customers(applicant):
		ensure_customer(applicant)
	(customer,) = get_customers(applicant)
	# The search index is not rebuilt: that reads every customer again.
	return frappe.rename_doc(
		"Customer", customer, student_id, force=True, show_alert=False, rebuild_search=False
	)


def create_student(applicant, line, admission, customer, values):
	student = map_student(applicant, line, admission.series_number)
	asked = [field.fieldname for field in get_asked_fields()]
	student.update({field: values.get(field) for field in (*asked, "joining_date")})
	# Enabled: a site can have it off by default for new students, and billing skips those.
	student.update({"admission": admission.name, "customer": customer, "enabled": 1})
	student.insert(set_name=admission.name)
	for row in student.guardians:  # their list of students; Student's own hook runs before the rows exist
		update_student_table(row.guardian)
	return student

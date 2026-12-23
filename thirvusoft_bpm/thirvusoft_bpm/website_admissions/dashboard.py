"""ADM-02: the website registration among the connections of its Student Applicant."""

from frappe import _


def get_applicant_dashboard(data):
	data.setdefault("fieldname", "student_applicant")
	data.setdefault("non_standard_fieldnames", {})["Website Registration"] = "student_applicant"
	data.setdefault("transactions", []).append(
		{"label": _("Registration"), "items": ["Website Registration"]}
	)
	return data

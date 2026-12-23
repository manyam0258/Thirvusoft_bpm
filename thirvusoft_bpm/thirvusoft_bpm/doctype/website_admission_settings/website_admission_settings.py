"""ADM-02: which website the registrations come from, and for which schools."""

import frappe
from frappe import _
from frappe.model.document import Document

from thirvusoft_bpm.thirvusoft_bpm.website_admissions.website import check_url


class WebsiteAdmissionSettings(Document):
	def validate(self):
		# Written by the fetch. A form opened before it would bring the old values back.
		for field in ("last_fetch_on", "last_fetch_result"):
			self.set(field, frappe.db.get_single_value(self.doctype, field, cache=False))
		if self.website_url:
			self.website_url = self.website_url.strip().rstrip("/")
			check_url(self.website_url)
		if "{year}" not in (self.applicant_series or ""):
			frappe.throw(_("The Applicant Series needs {year}, for example SR-{year}-"))
		schools = [line.edu_branch for line in self.schools]
		if len(schools) != len(set(schools)):
			frappe.throw(_("Enter each school only once."))
		if self.enabled:
			self.check_complete()

	def check_complete(self):
		missing = [
			_(self.meta.get_label(field))
			for field in ("website_url", "api_key", "first_year")
			if not self.get(field)
		]
		if missing:
			frappe.throw(_("Enter this first: {0}").format(", ".join(missing)))
		if not any(line.enabled for line in self.schools):
			frappe.throw(_("Switch on Fetch for at least one school."))

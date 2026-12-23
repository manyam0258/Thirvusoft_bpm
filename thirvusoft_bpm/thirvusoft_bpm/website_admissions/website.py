"""ADM-02: reading new registrations from the school's website. It is only read, never changed."""

from urllib.parse import urlsplit

import frappe
import requests
from frappe import _

from thirvusoft_bpm.thirvusoft_bpm.website_admissions.applicant import parse_number

PATH = "/api/erp/registrations"
TIMEOUT = 30  # seconds
LOCAL = ("localhost", "127.0.0.1")
# Translated where they are used.
REASONS = {
	401: "The website refused the API key.",
	404: "The website does not know this school or this address.",
	429: "The website refused the API key too often. Correct it and wait a few minutes.",
	503: "The connection is not set up on the website.",
}


class WebsiteError(frappe.ValidationError):
	pass


def check_url(url):
	"""The key travels with every request, so only over https (a local website for development excepted)."""
	parts = urlsplit(url)
	if not parts.hostname or parts.username or parts.query or parts.fragment:
		frappe.throw(_("Enter the website address like https://www.example.com"))
	if parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in LOCAL):
		frappe.throw(_("The website address must start with https://"))


def get_registrations(settings, school, after):
	"""The school's next registrations after a running number, and whether there are more."""
	try:
		response = requests.get(
			settings.website_url.rstrip("/") + PATH,
			params={"branch": school, "after": after, "from_year": settings.first_year},
			headers={"Authorization": f"Bearer {settings.get_password('api_key')}"},
			timeout=TIMEOUT,
			allow_redirects=False,  # the key stays with the address in the settings
		)
	except requests.RequestException:
		# Without the original: its text can hold the request.
		raise WebsiteError(_("The website could not be reached.")) from None
	if response.status_code != 200:
		reason = REASONS.get(response.status_code) or "The website answered with error {0}."
		raise WebsiteError(_(reason).format(response.status_code))
	return read_answer(response, school, after)


def read_answer(response, school, after):
	"""Nothing is stored from an answer that is not as agreed: a wrong running number would hide others."""
	try:
		answer = response.json()
		registrations, more = answer["registrations"], bool(answer["more"])
		last = after
		for data in registrations:
			number = parse_number(data["registrationNumber"])
			if not number or number[0] != school.upper() or number[1] != data["year"]:
				raise ValueError
			if type(data["submissionId"]) is not int or data["submissionId"] <= last:
				raise ValueError
			last = data["submissionId"]
		if more and not registrations:
			raise ValueError
	except (ValueError, KeyError, TypeError, AttributeError):
		raise WebsiteError(_("The website's answer is not as expected.")) from None
	return registrations, more

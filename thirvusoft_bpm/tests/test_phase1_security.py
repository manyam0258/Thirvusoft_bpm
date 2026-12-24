"""Phase 1 security regression tests (SEC-01..SEC-07).

Run only on an empty test site, never on a site with production data:
    bench --site fks-unittest run-tests --app thirvusoft_bpm --module thirvusoft_bpm.tests.test_phase1_security
"""

import ast
import os

import frappe
from frappe.tests import IntegrationTestCase as FrappeTestCase

from thirvusoft_bpm.thirvusoft_bpm.custom.py import razorpay_checkout, sales_invoice
from thirvusoft_bpm.thirvusoft_bpm.custom.py.payment_request import (
	custom_make_payment_request,
	make_payment_request_for,
)


class TestPaymentRequestEndpoint(FrappeTestCase):
	"""SEC-01: the override of core make_payment_request must keep core's guards."""

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_not_guest_callable(self):
		self.assertNotIn(custom_make_payment_request, frappe.guest_methods)
		self.assertIn(custom_make_payment_request, frappe.whitelisted)

	def test_internal_helper_not_whitelisted(self):
		self.assertNotIn(make_payment_request_for, frappe.whitelisted)

	def test_guest_is_rejected(self):
		frappe.set_user("Guest")
		with self.assertRaises(frappe.PermissionError):
			custom_make_payment_request(dt="Sales Invoice", dn="ACC-SINV-DOES-NOT-EXIST")

	def test_disallowed_reference_doctype(self):
		with self.assertRaises(frappe.ValidationError):
			custom_make_payment_request(dt="User", dn="Administrator")

	def test_dn_must_be_a_string(self):
		with self.assertRaises(frappe.ValidationError):
			custom_make_payment_request(dt="Sales Invoice", dn=["a", "b"])


class TestGuardianEmails(FrappeTestCase):
	"""SEC-02: guardian contact details must not be readable anonymously."""

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_not_guest_callable(self):
		self.assertNotIn(sales_invoice.guardian_emails, frappe.guest_methods)

	def test_guest_is_rejected(self):
		frappe.set_user("Guest")
		with self.assertRaises(frappe.PermissionError):
			sales_invoice.guardian_emails("EDU-STU-DOES-NOT-EXIST")

	def test_internal_helper_not_whitelisted(self):
		self.assertNotIn(sales_invoice.get_guardian_details, frappe.whitelisted)


class TestCheckExpiryDate(FrappeTestCase):
	"""SEC-03: public checkout helper answers only for Razorpay Payment Request links."""

	def test_unknown_token(self):
		self.assertEqual(razorpay_checkout.check_expiry_date("no-such-token"), razorpay_checkout.invalid_link())

	def test_non_string_token_never_opens_checkout(self):
		# Rejected either by Frappe's type-hint validation or by the isinstance
		# guard (the rate_limit wrapper can hide the hint); both are safe.
		try:
			result = razorpay_checkout.check_expiry_date(["x"])
		except frappe.FrappeTypeError:
			return
		self.assertEqual(result, razorpay_checkout.invalid_link())

	def test_non_payment_request_reference_is_rejected(self):
		request = frappe.get_doc(
			{
				"doctype": "Integration Request",
				"integration_request_service": "Razorpay",
				"reference_doctype": "User",
				"reference_docname": "Administrator",
				"status": "Queued",
			}
		).insert(ignore_permissions=True)
		self.assertEqual(razorpay_checkout.check_expiry_date(request.name), razorpay_checkout.invalid_link())


class TestRemovedEndpoints(FrappeTestCase):
	"""SEC-04/SEC-05: internal helpers and WhatsApp senders are no longer exposed."""

	def test_update_student_table_not_whitelisted(self):
		from thirvusoft_bpm.thirvusoft_bpm.custom.py.guardian import update_student_table

		self.assertNotIn(update_student_table, frappe.whitelisted)

	def test_whatsapp_doctypes_removed(self):
		for doctype in ("Whatsapp Settings", "Whatsapp Log"):
			self.assertFalse(frappe.db.exists("DocType", doctype), doctype)

	def test_whatsapp_patch_rerun_is_noop(self):
		# After migrate the doctypes and table are gone, so a re-run issues no DDL
		# (DDL would implicitly commit and break test rollback).
		from thirvusoft_bpm.patches.v15_1 import remove_whatsapp_doctypes

		self.assertFalse(frappe.db.table_exists("Whatsapp Log"))
		remove_whatsapp_doctypes.execute()


class TestHooks(FrappeTestCase):
	"""SEC-06: hooks.py must not silently drop handlers through duplicate keys."""

	def test_no_duplicate_keys_or_assignments(self):
		path = os.path.join(frappe.get_app_path("thirvusoft_bpm"), "hooks.py")
		with open(path) as f:
			tree = ast.parse(f.read())

		names = [
			node.targets[0].id
			for node in tree.body
			if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
		]
		self.assertEqual(sorted({n for n in names if names.count(n) > 1}), [])

		for node in ast.walk(tree):
			if isinstance(node, ast.Dict):
				keys = [k.value for k in node.keys if isinstance(k, ast.Constant)]
				self.assertEqual(sorted({k for k in keys if keys.count(k) > 1}), [])

	def test_doc_event_handlers_resolve(self):
		for doctype, events in frappe.get_hooks("doc_events", app_name="thirvusoft_bpm").items():
			for event, handlers in events.items():
				for handler in handlers if isinstance(handlers, list) else [handlers]:
					self.assertTrue(callable(frappe.get_attr(handler)), f"{doctype}.{event}: {handler}")

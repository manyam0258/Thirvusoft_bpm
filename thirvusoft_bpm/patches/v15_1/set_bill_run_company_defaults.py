"""BILL-21: default Bill Run settings on the Company.

User decision 2026-12-21 (OQ-36): Full Year Discount = 5% for every company. The discount account is the
company's "1951 Fees Full Year" account, which Full Year invoices use today (set by hand on every draft).
Only companies with that account (the Full Year setup) are touched; values already set are kept.
Cost centers per installment are left empty here (pending confirmation; empty = keep the structure's).
Idempotent.
"""

import frappe
from frappe.modules.utils import sync_customizations
from frappe.utils import flt

FULL_YEAR_DISCOUNT = 5
FULL_YEAR_ACCOUNT_NUMBER = "1951"


def execute():
	# Customisations are synced after post-model-sync patches; make sure the Company fields exist now.
	sync_customizations("thirvusoft_bpm")

	for company in frappe.get_all("Company", pluck="name"):
		account = frappe.db.get_value(
			"Account",
			{"company": company, "account_number": FULL_YEAR_ACCOUNT_NUMBER, "is_group": 0},
			"name",
		)
		if not account:
			continue

		current = frappe.db.get_value(
			"Company", company, ["custom_full_year_discount", "custom_full_year_discount_account"], as_dict=True
		)
		values = {}
		if not flt(current.custom_full_year_discount):
			values["custom_full_year_discount"] = FULL_YEAR_DISCOUNT
		if not current.custom_full_year_discount_account:
			values["custom_full_year_discount_account"] = account
		if values:
			frappe.db.set_value("Company", company, values, update_modified=False)

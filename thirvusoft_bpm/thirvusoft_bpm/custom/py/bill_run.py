"""BILL-21: origin-driven defaults for the bill run.

The installment type, cost center and Full Year discount are decided once, on the Fee Schedule,
and copied to every invoice it creates, so staff no longer bulk-edit the draft invoices.

- Fee Schedule: Installment Type (per row of the Create Fee Schedule dialog, required before submit),
  cost center from the Company's per-installment setting, Full Year discount from the Company.
- Sales Invoice made from a Fee Schedule: Debit To from the schedule's receivable account; for Full Year,
  the additional discount and its account.

Company settings (section "Bill Run"): custom_full_year_discount, custom_full_year_discount_account,
custom_cost_center_installment_i / _ii / _iii, custom_cost_center_full_year.
"""

import frappe
from frappe import _
from frappe.utils import flt

FULL_YEAR = "Full Year"
TERM_INSTALLMENTS = ("Installment I", "Installment II", "Installment III")
INSTALLMENT_TYPES = (*TERM_INSTALLMENTS, FULL_YEAR)

COST_CENTER_FIELD = {
	"Installment I": "custom_cost_center_installment_i",
	"Installment II": "custom_cost_center_installment_ii",
	"Installment III": "custom_cost_center_installment_iii",
	FULL_YEAR: "custom_cost_center_full_year",
}


def get_company_settings(company):
	fields = ["custom_full_year_discount", "custom_full_year_discount_account", *COST_CENTER_FIELD.values()]
	return frappe.db.get_value("Company", company, fields, as_dict=True) or frappe._dict()


def get_installment_cost_center(company, installment_type):
	fieldname = COST_CENTER_FIELD.get(installment_type)
	if not (company and fieldname):
		return None
	return get_company_settings(company).get(fieldname)


# ---------------------------------------------------------------- Fee Schedule


def get_structure_installment(fee_structure):
	return frappe.db.get_value("Fee Structure", fee_structure, "custom_installment") if fee_structure else None


def fee_schedule_validate(doc, method=None):
	"""doc_events: Fee Schedule.validate."""
	if not doc.get("custom_installment_type"):
		# Only Full Year structures are unambiguous; one term structure serves Installment I, II and III.
		if get_structure_installment(doc.fee_structure) == FULL_YEAR:
			doc.custom_installment_type = FULL_YEAR

	installment_type = doc.get("custom_installment_type")
	if not installment_type:
		return

	if doc.is_new() or doc.has_value_changed("custom_installment_type"):
		cost_center = get_installment_cost_center(doc.company, installment_type)
		if cost_center:
			doc.cost_center = cost_center

	if installment_type == FULL_YEAR:
		if not flt(doc.get("custom_full_year_discount")) and (
			doc.is_new() or doc.has_value_changed("custom_installment_type")
		):
			doc.custom_full_year_discount = flt(get_company_settings(doc.company).get("custom_full_year_discount"))
	elif flt(doc.get("custom_full_year_discount")):
		frappe.throw(
			_("Full Year Discount is only allowed on Full Year fee schedules, not on {0}.").format(
				frappe.bold(installment_type)
			),
			title=_("Full Year Discount"),
		)


def fee_schedule_before_submit(doc, method=None):
	"""doc_events: Fee Schedule.before_submit.

	Required only for installment structures (Fee Structure "Installment" set); Annual Fee and other
	untagged structures carry on without a type, as today.
	"""
	if not doc.get("custom_installment_type") and get_structure_installment(doc.fee_structure):
		frappe.throw(
			_("Set the Installment Type before submitting the Fee Schedule."),
			title=_("Installment Type missing"),
		)


@frappe.whitelist()
def get_suggested_installment_type(fee_structure):
	"""Default for the Create Fee Schedule dialog.

	Full Year structures -> Full Year. Term structures (reused for every term) -> the first term not
	yet billed from this structure, so a structure billed in April suggests Installment II in July.
	"""
	frappe.has_permission("Fee Structure", "read", fee_structure, throw=True)

	structure_installment = get_structure_installment(fee_structure)
	if not structure_installment:
		return None  # Annual Fee and other untagged structures: no installment
	if structure_installment == FULL_YEAR:
		return FULL_YEAR

	schedules = frappe.get_all(
		"Fee Schedule",
		filters={"fee_structure": fee_structure, "docstatus": ["<", 2]},
		fields=["name", "custom_installment_type"],
	)
	used = {s.custom_installment_type for s in schedules}
	# Schedules made before BILL-21 carry no type; their invoices do (set by hand).
	untyped = [s.name for s in schedules if not s.custom_installment_type]
	if untyped:
		used.update(
			frappe.get_all(
				"Sales Invoice",
				filters={"fee_schedule": ["in", untyped], "docstatus": ["<", 2]},
				distinct=True,
				pluck="custom_installment_type",
			)
		)
	for installment in TERM_INSTALLMENTS:
		if installment not in used:
			return installment
	return None


# ---------------------------------------------------------------- Sales Invoice


def sales_invoice_before_validate(doc, method=None):
	"""doc_events: Sales Invoice.before_validate.

	Runs before ERPNext computes totals, so the discount is part of the first calculation.
	Only for new invoices made from a Fee Schedule; manual invoices are left alone.
	"""
	if not doc.is_new() or doc.get("is_return") or not doc.get("fee_schedule"):
		return

	schedule = frappe.db.get_value(
		"Fee Schedule",
		doc.fee_schedule,
		["receivable_account", "custom_installment_type", "custom_full_year_discount", "company"],
		as_dict=True,
	)
	if not schedule:
		return

	if schedule.receivable_account:
		doc.debit_to = schedule.receivable_account

	if schedule.custom_installment_type and not doc.get("custom_installment_type"):
		doc.custom_installment_type = schedule.custom_installment_type

	if schedule.custom_installment_type == FULL_YEAR and flt(schedule.custom_full_year_discount):
		doc.apply_discount_on = "Grand Total"
		doc.additional_discount_percentage = flt(schedule.custom_full_year_discount)
		discount_account = get_company_settings(schedule.company or doc.company).get(
			"custom_full_year_discount_account"
		)
		if discount_account:
			doc.additional_discount_account = discount_account

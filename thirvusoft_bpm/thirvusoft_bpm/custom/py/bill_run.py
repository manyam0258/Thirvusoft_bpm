"""BILL-21: origin-driven defaults for the bill run.

The installment type and Full Year discount are decided once, on the Fee Schedule, and copied to every
invoice it creates, so staff no longer bulk-edit the draft invoices.

- Fee Schedule: Installment Type (per row of the Create Fee Schedule dialog, required before submit for
  installment structures), Full Year discount from the Company.
- Sales Invoice made from a Fee Schedule: Debit To from the schedule's receivable account; for Full Year,
  the additional discount and its account; for Installment I to III, Allocate Advances (BILL-29).

Cost center is not set here: the client sets it on the Fee Structure (user, 2026-12-21), and Education
carries it to the schedule (fetch_from, re-fetched on every draft save) and to the invoice header.

Company settings (section "Bill Run"): custom_full_year_discount, custom_full_year_discount_account.
"""

import frappe
from frappe import _
from frappe.utils import flt

from thirvusoft_bpm.thirvusoft_bpm.custom.py.program_enrollment import get_exited_students

FULL_YEAR = "Full Year"
TERM_INSTALLMENTS = ("Installment I", "Installment II", "Installment III")
INSTALLMENT_TYPES = (*TERM_INSTALLMENTS, FULL_YEAR)


def get_company_settings(company):
	fields = ["custom_full_year_discount", "custom_full_year_discount_account"]
	return frappe.db.get_value("Company", company, fields, as_dict=True) or frappe._dict()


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
	check_exited_students(doc)


def check_exited_students(doc):
	"""ENR-01: no invoice for a student who left. Disabling an enrollment sets the student inactive in the
	groups; this stops a run if a group still has such a student active (e.g. set active again by hand)."""
	groups = [row.student_group for row in doc.student_groups if row.student_group]
	if not groups:
		return
	members = frappe.get_all(
		"Student Group Student",
		filters={"parenttype": "Student Group", "parent": ["in", groups], "active": 1},
		fields=["parent", "student"],
	)
	exited = get_exited_students([row.student for row in members], doc.academic_year, doc.program)
	if exited:
		listing = ", ".join(sorted({f"{row.student} ({row.parent})" for row in members if row.student in exited}))
		frappe.throw(
			_("These students left (enrollment disabled) but are active in the student groups. Set them inactive, then submit: {0}").format(
				listing
			),
			title=_("Students who left"),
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

	if doc.get("custom_installment_type") in TERM_INSTALLMENTS:
		doc.allocate_advances_automatically = 1  # filled by fee_advances (BILL-29)

	if schedule.custom_installment_type == FULL_YEAR and flt(schedule.custom_full_year_discount):
		doc.apply_discount_on = "Grand Total"
		doc.additional_discount_percentage = flt(schedule.custom_full_year_discount)
		discount_account = get_company_settings(schedule.company or doc.company).get(
			"custom_full_year_discount_account"
		)
		if discount_account:
			doc.additional_discount_account = discount_account

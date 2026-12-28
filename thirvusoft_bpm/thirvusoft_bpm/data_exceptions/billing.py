"""Billing checks: installments not billed or billed twice, drafts left over, and invoices whose
installment type or receivable account is wrong."""

from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import add_days, cstr, flt, formatdate, getdate, nowdate

from thirvusoft_bpm.thirvusoft_bpm.data_exceptions.bills import (
	FULL_YEAR,
	TERMS,
	get_cancelled_by_credit_note,
	get_full_year_orders,
	get_student_invoices,
	get_term_bills,
	get_term_runs,
)
from thirvusoft_bpm.thirvusoft_bpm.data_exceptions.common import (
	get_academic_years,
	get_edu_branches,
	get_enrollments,
	get_fee_accounts,
	get_leaving_students,
	get_manual_invoice_year,
	get_years_to_check,
)
from thirvusoft_bpm.thirvusoft_bpm.data_exceptions.registry import check, row

AREA = "Billing"
ROLES = ("Accounts User", "Accounts Manager")


def get_full_year_invoices(invoices):
	"""The Full Year invoices among `invoices` that still stand, drafts included."""
	full_year = [i for i in invoices if not i.is_return and i.custom_installment_type == FULL_YEAR]
	cancelled = get_cancelled_by_credit_note([i.name for i in full_year])
	return [i for i in full_year if i.name not in cancelled]


def not_billed_row(enrollment, year, part, problem, company, since):
	return row(
		"Program Enrollment",
		enrollment.name,
		problem,
		part=part,
		student=enrollment.student,
		edu_branch=enrollment.edu_branch,
		company=company,
		since=since,
		academic_year=year,
	)


@check(
	"B1",
	title="Installment not billed",
	area=AREA,
	severity="High",
	roles=ROLES,
	description="The installment was billed for the class, but this student has no bill for it.",
	how_to_fix="Create the invoice for this student. If the student left, tick Disabled on the enrollment.",
	days=7,
)
def installment_not_billed(days):
	latest_joined = getdate(add_days(nowdate(), -days))
	rows = []
	for year in get_years_to_check("B1"):
		enrollments = get_enrollments(year)
		invoices = get_student_invoices(year)
		bills = get_term_bills(year, invoices)
		runs = get_term_runs(year, enrollments, bills)
		leaving = get_leaving_students(enrollments)
		full_year = {invoice.student for invoice in get_full_year_invoices(invoices)}
		ordered = {order.student for order in get_full_year_orders(year)}

		# Of two enrollments only the latest is checked (E6 reports the double).
		for enrollment in {e.student: e for e in enrollments}.values():
			class_runs = runs.get((enrollment.edu_branch, enrollment.program))
			if not class_runs or enrollment.student in leaving:
				continue
			mine = bills.get(enrollment.student, [])

			if not mine:
				if enrollment.joined > latest_joined:
					continue  # a new student: give the office the waiting days
				problem = _("No installment billed this year.")
				if enrollment.student in full_year:
					problem += " " + _("There is only a Full Year invoice.")
				elif enrollment.student in ordered:
					problem += " " + _("There is only a Full Year order.")
				company = next(iter(class_runs.values())).company
				rows.append(not_billed_row(enrollment, year, "none", problem, company, enrollment.joined))
				continue

			for installment, run in class_runs.items():
				if enrollment.joined > run.date:
					continue  # who joins later is billed by hand
				next_date = min((r.date for r in class_runs.values() if r.date > run.date), default=None)
				# Staff sometimes leave the type empty or pick the wrong one: the date counts too.
				covered = any(
					bill.custom_installment_type == installment
					or (
						run.date <= getdate(bill.posting_date)
						and (not next_date or getdate(bill.posting_date) < next_date)
					)
					for bill in mine
				)
				if not covered:
					problem = _("{0} not billed (class billed on {1}).").format(
						installment, formatdate(run.date)
					)
					rows.append(not_billed_row(enrollment, year, installment, problem, run.company, run.date))
	return rows


def get_doubles(invoices):
	"""The largest group of invoices of about the same amount, largest first: each total at least 90% of the
	next larger one. Of two groups of one size, that of the higher amounts. Empty when none."""
	groups = []
	billed = [invoice for invoice in invoices if flt(invoice.grand_total) > 0]
	for invoice in sorted(billed, key=lambda i: flt(i.grand_total), reverse=True):
		if groups and flt(invoice.grand_total) >= 0.9 * flt(groups[-1][-1].grand_total):
			groups[-1].append(invoice)
		else:
			groups.append([invoice])
	largest = max(groups, key=len, default=[])
	return largest if len(largest) > 1 else []


@check(
	"B2",
	title="Installment billed twice",
	area=AREA,
	severity="High",
	roles=ROLES,
	description="Two invoices of about the same amount for the same installment.",
	how_to_fix="If it is a double bill, make a credit note or cancel one invoice. If one of them is for "
	"another installment, accept it with that reason.",
)
def installment_billed_twice(days):
	rows = []
	for year in get_years_to_check("B2"):
		enrollments = get_enrollments(year)
		invoices = get_student_invoices(year)
		bills = get_term_bills(year, invoices)
		runs = get_term_runs(year, enrollments, bills)
		billed = defaultdict(set)  # student: the installments billed for the student's classes
		for enrollment in enrollments:
			billed[enrollment.student].update(runs.get((enrollment.edu_branch, enrollment.program), {}))

		groups = defaultdict(list)  # (student, installment): submitted invoices
		# A Full Year invoice on the fee account is also a term bill: it must not count twice.
		term_bills = [b for mine in bills.values() for b in mine if b.custom_installment_type in TERMS]
		for invoice in term_bills + get_full_year_invoices(invoices) + get_full_year_orders(year):
			if invoice.docstatus == 1:
				groups[(invoice.student, invoice.custom_installment_type)].append(invoice)

		doubles = {key: found for key, group in groups.items() if (found := get_doubles(group))}
		branches = get_edu_branches({student for student, _installment in doubles})
		for (student, installment), found in doubles.items():
			latest = max(found, key=lambda i: (i.posting_date, i.creation, i.name))
			problem = _("{0} {1} bills of about the same amount: {2}.").format(
				len(found), installment, ", ".join(sorted(invoice.name for invoice in found))
			)
			if installment in TERMS:
				have = {bill.custom_installment_type for bill in bills.get(student, [])}
				other = next((t for t in TERMS if t in billed.get(student, ()) and t not in have), None)
				if other:
					problem += " " + _(
						"There is no {0} invoice, so one of them may be {0} with the wrong type."
					).format(other)
			rows.append(
				row(
					latest.get("doctype") or "Sales Invoice",
					latest.name,
					problem,
					part=installment,
					key=f"{student}|{year}|{installment}",  # the latest invoice can change
					student=student,
					edu_branch=branches.get(student),
					company=latest.company,
					amount=found[1].grand_total,
					since=latest.posting_date,
					academic_year=year,
				)
			)
	return rows


def get_submitted_by_type(year):
	"""{(student, installment type): name of a submitted invoice of the year}."""
	invoices = [
		invoice
		for invoice in get_student_invoices(year)
		if invoice.docstatus == 1 and not invoice.is_return and invoice.custom_installment_type
	]
	cancelled = get_cancelled_by_credit_note([invoice.name for invoice in invoices])
	found = {}
	for invoice in invoices:  # oldest first
		if invoice.name not in cancelled:
			found.setdefault((invoice.student, invoice.custom_installment_type), invoice.name)
	return found


@check(
	"B3",
	title="Draft invoice not finished",
	area=AREA,
	severity="Medium",
	roles=ROLES,
	description="A student invoice or Full Year order that is still a draft after the waiting days.",
	how_to_fix="Submit it, or delete the draft.",
	days=7,
)
def draft_invoice(days):
	drafts = frappe.db.sql(
		"""
		select si.name, si.student, si.company, si.creation, si.posting_date, si.custom_installment_type,
			si.grand_total, si.is_return, si.fee_schedule, fs.academic_year as schedule_year,
			pe.academic_year as enrollment_year
		from `tabSales Invoice` si
		left join `tabFee Schedule` fs on fs.name = si.fee_schedule
		left join `tabProgram Enrollment` pe on pe.name = si.program_enrollment
		where si.docstatus = 0 and ifnull(si.student, '') != '' and si.creation < %(before)s
		order by si.name
		""",
		{"before": add_days(nowdate(), 1 - days)},
		as_dict=True,
	)
	rows = get_draft_order_rows(days)
	if not drafts:
		return rows

	years = get_academic_years()
	submitted = {}  # year: get_submitted_by_type(year)
	branches = get_edu_branches({draft.student for draft in drafts})
	for draft in drafts:
		made = getdate(draft.creation)
		if draft.is_return:
			problem = _("Draft credit note since {0}.").format(formatdate(made))
		else:
			problem = _("Draft since {0}.").format(formatdate(made))
		if draft.fee_schedule:
			year = draft.schedule_year
		else:
			year = get_manual_invoice_year(draft.posting_date, draft.enrollment_year, years)
		installment = draft.custom_installment_type
		if year and installment and not draft.is_return:
			if year not in submitted:
				submitted[year] = get_submitted_by_type(year)
			other = submitted[year].get((draft.student, installment))
			if other:
				problem += " " + _(
					"{0} is already submitted for {1}: delete the draft if it is a copy."
				).format(other, installment)
		rows.append(
			row(
				"Sales Invoice",
				draft.name,
				problem,
				student=draft.student,
				edu_branch=branches.get(draft.student),
				company=draft.company,
				amount=draft.grand_total,
				since=made,
			)
		)
	return rows


def get_draft_order_rows(days):
	"""BILL-22: a draft order is an offer that never reached the parents."""
	drafts = frappe.get_all(
		"Sales Order",
		filters={
			"docstatus": 0,
			"custom_installment_type": FULL_YEAR,
			"creation": ["<", add_days(nowdate(), 1 - days)],
		},
		fields=["name", "student", "company", "creation", "grand_total"],
		order_by="name",
	)
	branches = get_edu_branches({draft.student for draft in drafts})
	return [
		row(
			"Sales Order",
			draft.name,
			_("Draft since {0}.").format(formatdate(getdate(draft.creation))),
			student=draft.student,
			edu_branch=branches.get(draft.student),
			company=draft.company,
			amount=draft.grand_total,
			since=getdate(draft.creation),
		)
		for draft in drafts
	]


def get_expected_type(invoice, structure_type):
	"""None when the type of an invoice made from a Fee Schedule is right; else what it should be. The Fee
	Structure decides the kind of type, the schedule the exact one."""
	found = cstr(invoice.custom_installment_type)
	scheduled = cstr(invoice.schedule_installment_type)
	if structure_type is not None:
		allowed = TERMS if structure_type in TERMS else (structure_type,)
		if found not in allowed:
			if scheduled in allowed and scheduled:
				return scheduled
			if structure_type in TERMS:
				return _("an installment")
			return structure_type or _("no type")
	if scheduled and found != scheduled:
		return scheduled
	return None


@check(
	"B5",
	title="Wrong installment type or account",
	area=AREA,
	severity="Medium",
	roles=ROLES,
	description="The installment type does not match the fee structure, or the invoice is on the wrong "
	"receivable account (Full Year or term).",
	how_to_fix="On a draft, correct the type or the account. A submitted invoice cannot be changed: check "
	"the amounts, then cancel and amend it, or accept it with a reason.",
)
def wrong_type_or_account(days):
	structures = frappe.get_all(
		"Fee Structure", fields=["name", "custom_installment", "receivable_account", "company", "docstatus"]
	)
	types = {structure.name: cstr(structure.custom_installment) for structure in structures}
	fee_accounts = set(get_fee_accounts().values())
	# Full Year bills are booked apart from the fees; a company without such an account has no rule.
	full_year_accounts = {
		(structure.company, structure.receivable_account)
		for structure in structures
		if structure.docstatus == 1
		and structure.custom_installment == FULL_YEAR
		and structure.receivable_account
		and structure.receivable_account not in fee_accounts
	}
	with_full_year_account = {company for company, _account in full_year_accounts}

	rows = []
	for year in get_years_to_check("B5"):
		invoices = [invoice for invoice in get_student_invoices(year) if not invoice.is_return]
		cancelled = get_cancelled_by_credit_note([invoice.name for invoice in invoices])
		invoices = [invoice for invoice in invoices if invoice.name not in cancelled]
		branches = get_edu_branches({invoice.student for invoice in invoices if not invoice.fee_schedule})
		wrong = defaultdict(list)  # (fee schedule, type found): [(invoice, expected)]
		for invoice in invoices:
			found = cstr(invoice.custom_installment_type)
			if invoice.fee_schedule:
				expected = get_expected_type(invoice, types.get(invoice.fee_structure))
				if expected:
					wrong[(invoice.fee_schedule, found)].append((invoice, expected))
				continue
			on_account = (invoice.company, invoice.debit_to) in full_year_accounts
			if on_account and found != FULL_YEAR:
				problem = _("On the Full Year account, but the type is {0}.").format(found or _("empty"))
			elif found == FULL_YEAR and not on_account and invoice.company in with_full_year_account:
				problem = _("Type Full Year, but not on the Full Year account.")
			else:
				continue
			rows.append(
				row(
					"Sales Invoice",
					invoice.name,
					problem,
					student=invoice.student,
					edu_branch=branches.get(invoice.student),
					company=invoice.company,
					since=invoice.posting_date,
					academic_year=year,
				)
			)

		for (schedule, found), group in wrong.items():
			first, expected = group[0]  # oldest
			rows.append(
				row(
					"Fee Schedule",
					schedule,
					(
						_("{0} invoice has the type {1}, expected {2}.")
						if len(group) == 1
						else _("{0} invoices have the type {1}, expected {2}.")
					).format(len(group), found or _("empty"), expected),
					part=found,
					company=first.company,
					since=first.posting_date,
					academic_year=year,
				)
			)
	return rows

"""The list of checks and the shape of what they report. A check only reads; register.py writes the rows."""

from collections.abc import Callable
from dataclasses import dataclass
from importlib import import_module

import frappe

AREAS = ("Enrollment", "Billing", "Payments", "Transfer Certificate", "System")
# The names of the modules in this package that define checks.
CHECK_MODULES = ("admissions", "enrollment", "exits", "billing", "payments", "system")


@dataclass(frozen=True)
class Check:
	code: str  # "E1"; name of the Data Exception Check
	title: str
	area: str  # one of AREAS
	severity: str  # High / Medium / Low (default, staff can change it)
	roles: tuple  # default roles (staff can change them)
	description: str
	how_to_fix: str
	days: int  # default waiting days; 0 = the check has no waiting time
	find: Callable  # find(days) -> list of row()


CHECKS = {}  # code -> Check


def check(code, *, title, area, severity, roles, description, how_to_fix, days=0):
	"""Decorator: register the decorated find(days) function as a check."""

	def register_check(find):
		CHECKS[code] = Check(
			code=code,
			title=title,
			area=area,
			severity=severity,
			roles=tuple(roles),
			description=description,
			how_to_fix=how_to_fix,
			days=days,
			find=find,
		)
		return find

	return register_check


def get_checks():
	"""{code: Check}. Importing the check modules (once, Python caches them) fills the list."""
	for module in CHECK_MODULES:
		import_module(f"{__package__}.{module}")
	return CHECKS


def row(
	reference_doctype,
	reference_name,
	problem,
	*,
	part=None,
	key=None,
	student=None,
	edu_branch=None,
	company=None,
	amount=0,
	since=None,
	academic_year=None,
):
	"""One problem found by a check. `part` separates two problems of one check on the same record; `key`
	replaces the default identity when the reference can change."""
	return frappe._dict(
		reference_doctype=reference_doctype,
		reference_name=reference_name,
		problem=problem,
		part=part,
		key=key,
		student=student,
		edu_branch=edu_branch,
		company=company,
		amount=amount,
		since=since,
		academic_year=academic_year,
	)

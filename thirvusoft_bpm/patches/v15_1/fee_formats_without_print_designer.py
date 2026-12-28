"""UPG-05: the four fee print formats no longer need Print Designer.

Idempotent; the old designs stay as disabled copies named "<format> (old)". See fee_print_formats/__init__.py.
"""

from thirvusoft_bpm.thirvusoft_bpm.fee_print_formats import FORMATS, replace_design


def execute():
	for name in FORMATS:
		replace_design(name)

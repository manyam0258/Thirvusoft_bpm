"""ADM-02: small helpers for the texts and numbers of admissions."""

import re

LINE = 140  # characters in a Data field


def parse_number(text):
	"""("ABC", 2028, 42) for "ABC-2028-042", also as staff typed it: "ABC - 2028 - 42"."""
	match = re.fullmatch(r"\s*([A-Za-z]+)\s*-\s*(\d{4})\s*-\s*(\d+)\s*", text or "")
	return match and (match[1].upper(), int(match[2]), int(match[3]))


def short(value):
	return " ".join(str(value or "").split())[:LINE]


def fill_number(pattern, number):
	"""Like Frappe's own number series: "ABC{####}" and 42 give "ABC0042", "abc{#}" gives "abc42"."""
	return re.sub(r"\{(#+)\}", lambda place: str(number).zfill(len(place[1])), pattern or "")

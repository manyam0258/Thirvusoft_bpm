"""ADM-02: small helpers for text from the school's website."""

import re

LINE = 140  # characters in a Data field


def parse_number(text):
	"""("ABC", 2028, 42) for "ABC-2028-042", also as staff typed it: "ABC - 2028 - 42"."""
	match = re.fullmatch(r"\s*([A-Za-z]+)\s*-\s*(\d{4})\s*-\s*(\d+)\s*", text or "")
	return match and (match[1].upper(), int(match[2]), int(match[3]))


def short(value):
	return " ".join(str(value or "").split())[:LINE]

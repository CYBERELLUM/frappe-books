"""Strict parsers for the amounts and dates that exports write in many shapes."""

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

DATE_FORMATS = (
	"%Y-%m-%d",
	"%m/%d/%Y",
	"%m/%d/%y",
	"%d/%m/%Y",
	"%Y/%m/%d",
	"%d-%b-%Y",
	"%b %d, %Y",
	"%d %b %Y",
	"%Y-%m-%dT%H:%M:%S",
)


class ParseError(ValueError):
	pass


def money(value) -> Decimal:
	"""Parse '1,234.50', '(1,234.50)', '-$1234.5', '1234.50 CR', '' (zero) into a Decimal."""
	if value is None:
		return Decimal(0)
	if isinstance(value, (int, float, Decimal)):
		return Decimal(str(value))
	text = str(value).strip()
	if not text:
		return Decimal(0)
	negative = text.startswith("(") and text.endswith(")")
	if re.search(r"\bCR\b", text, re.I):
		negative = not negative
	text = re.sub(r"[^\d.\-]", "", text.replace("(", "").replace(")", ""))
	if text.count("-") and not text.startswith("-"):
		raise ParseError(f"Amount not understood: {value!r}")
	try:
		amount = Decimal(text or "0")
	except InvalidOperation as e:
		raise ParseError(f"Amount not understood: {value!r}") from e
	return -amount if negative else amount


def day(value, day_first: bool = False) -> date | None:
	if value in (None, ""):
		return None
	if isinstance(value, datetime):
		return value.date()
	if isinstance(value, date):
		return value
	text = str(value).strip()
	formats = DATE_FORMATS if not day_first else ("%d/%m/%Y", "%d/%m/%y", *DATE_FORMATS)
	for fmt in formats:
		try:
			return datetime.strptime(text[:19] if "T" in fmt else text, fmt).date()
		except ValueError:
			continue
	# Microsoft JSON dates used by Xero: /Date(1700000000000+0000)/
	if match := re.match(r"/Date\((\d+)", text):
		return datetime.utcfromtimestamp(int(match.group(1)) / 1000).date()
	raise ParseError(f"Date not understood: {value!r}")


def clean(value) -> str:
	return re.sub(r"\s+", " ", str(value or "")).strip()

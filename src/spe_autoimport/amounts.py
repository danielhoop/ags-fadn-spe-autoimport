"""Parsing of source amounts without floating-point conversion."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

_AMOUNT = re.compile(r"^\s*(?P<open>\()?(?P<sign>[+-])?\s*(?P<number>(?:\d[\d'’`\u00a0\u202f ]*|\d+)(?:[.,]\d+)?)(?P<trail>-)?\)?\s*$")


def normalize_swiss_amount(raw: str) -> Decimal | None:
    """Parse Swiss-style raw amounts without passing through float.

    Apostrophes and spaces are grouping separators. A single comma or dot at
    the end is treated as the decimal separator; repeated/mixed separators that
    cannot be parsed unambiguously return ``None``.
    """
    if not isinstance(raw, str) or not raw.strip() or raw.strip() in {"-", "–", "—"}:
        return None
    value = raw.strip().replace("’", "'").replace("`", "'")
    match = _AMOUNT.fullmatch(value)
    if not match:
        return None
    if bool(match.group("open")) != value.endswith(")"):
        return None
    if (match.group("open") and (match.group("sign") or match.group("trail"))) or (
        match.group("sign") and match.group("trail")
    ):
        return None
    number = match.group("number").replace("'", "").replace("\u00a0", "").replace("\u202f", "").replace(" ", "")
    if "," in number and "." in number:
        # European formatting: 1.234,56. Reject the reverse order.
        if number.rfind(",") > number.rfind(".") and number.count(",") == 1:
            number = number.replace(".", "").replace(",", ".")
        else:
            return None
    elif "," in number:
        if number.count(",") != 1:
            return None
        number = number.replace(",", ".")
    elif number.count(".") > 1:
        # Dots may group thousands only when every trailing group has 3 digits.
        parts = number.split(".")
        if len(parts) < 2 or any(len(part) != 3 for part in parts[1:]):
            return None
        number = "".join(parts)
    try:
        amount = Decimal(number)
    except InvalidOperation:
        return None
    if match.group("open") or match.group("trail"):
        amount = -amount
    if match.group("sign") == "-":
        amount = -amount
    return amount


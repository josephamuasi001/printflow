"""Money and measured quantities: exact conversion and rounding (Phase 6).

Rules (owner's decisions):

- Amounts are Ghana cedis (GHS) stored as whole pesewas (GH₵1.00 == 100).
- Calculations use ``Decimal``, never binary floats.
- Every rounding is half-up to the nearest pesewa (0.005 -> 0.01). There is
  no cash rounding (no rounding to 5 or 10 pesewas).

Inputs arrive as TEXT ("0.70", "12", "12.5"). Floats are refused everywhere,
because a float such as 0.7 is really 0.6999999999999999555910790149937...
and silently rounding it would hide mistakes. This module is the only place
where cedis become pesewas.
"""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal

PESEWAS_PER_CEDI = 100
BASIS_POINTS_PER_PERCENT = 100
BASIS_POINTS_WHOLE = 10_000  # 100.00 %

# Up to GH₵9,999,999.99 for a single price: far above any print-shop rate,
# and small enough that totals stay well inside SQLite's 64-bit integers.
MAX_AMOUNT_PESEWAS = 999_999_999

_AMOUNT_PATTERN = re.compile(r"(?P<whole>[0-9]{1,7})(?:\.(?P<fraction>[0-9]{1,2}))?")
_DECIMAL_PATTERN = re.compile(r"(?P<whole>[0-9]{1,9})(?:\.(?P<fraction>[0-9]+))?")
_PERCENT_PATTERN = re.compile(r"(?P<whole>[0-9]{1,3})(?:\.(?P<fraction>[0-9]{1,2}))?")


class MoneyInputError(ValueError):
    """A typed amount, quantity or percentage is not acceptable.

    ``str(error)`` is a message that can be shown to staff.
    """


def _text(value: object, what: str) -> str:
    # bool is checked first: True is an int in Python but never an amount.
    if isinstance(value, bool) or not isinstance(value, str):
        raise MoneyInputError(f"Enter the {what} as text, for example \"12.50\".")
    return value.strip()


def parse_amount(value: object, *, what: str = "amount") -> int:
    """Cedis typed as text -> pesewas. ``"0.70"`` -> 70, ``"12"`` -> 1200.

    Accepts at most two decimal places (a pesewa is the smallest unit), no
    sign, no thousands separators, no exponent.
    """
    text = _text(value, what)
    match = _AMOUNT_PATTERN.fullmatch(text)
    if match is None:
        raise MoneyInputError(
            f"The {what} must be a number of cedis with at most two decimal places, for example 12.50."
        )
    whole = int(match["whole"])
    fraction = (match["fraction"] or "").ljust(2, "0")
    return whole * PESEWAS_PER_CEDI + int(fraction or "0")


def format_amount(pesewas: int) -> str:
    """Pesewas -> cedis text with two decimals: 70 -> "0.70", -1250 -> "-12.50"."""
    if isinstance(pesewas, bool) or not isinstance(pesewas, int):
        raise TypeError("format_amount expects an int number of pesewas")
    sign = "-" if pesewas < 0 else ""
    whole, fraction = divmod(abs(pesewas), PESEWAS_PER_CEDI)
    return f"{sign}{whole}.{fraction:02d}"


def round_pesewas(value: Decimal) -> int:
    """Round an exact Decimal number of pesewas half-up to a whole pesewa."""
    if not isinstance(value, Decimal):
        raise TypeError("round_pesewas expects a Decimal")
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def parse_decimal(
    value: object, *, what: str, max_decimals: int, minimum: Decimal, maximum: Decimal
) -> Decimal:
    """A measured quantity (metres, hours, pages...) typed as text, or a whole int.

    Floats are refused. The number of decimal places is limited so that
    results are exact (for example metres to the millimetre: 3 places).
    """
    if isinstance(value, bool):
        raise MoneyInputError(f"The {what} must be a number.")
    if isinstance(value, int):
        number = Decimal(value)
    else:
        text = _text(value, what)
        match = _DECIMAL_PATTERN.fullmatch(text)
        if match is None:
            raise MoneyInputError(f"The {what} must be a number such as 2 or 2.5.")
        fraction = match["fraction"] or ""
        if len(fraction) > max_decimals:
            if max_decimals == 0:
                raise MoneyInputError(f"The {what} must be a whole number.")
            raise MoneyInputError(f"The {what} can have at most {max_decimals} decimal places.")
        number = Decimal(text)
    if not minimum <= number <= maximum:
        raise MoneyInputError(f"The {what} must be between {minimum} and {maximum}.")
    return number


def parse_percent(value: object, *, what: str = "percentage") -> int:
    """A percentage typed as text -> basis points. "10" -> 1000, "2.5" -> 250.

    0 to 100 with at most two decimal places.
    """
    text = _text(value, what)
    match = _PERCENT_PATTERN.fullmatch(text)
    if match is None:
        raise MoneyInputError(f"The {what} must be a number from 0 to 100 with at most two decimal places.")
    fraction = (match["fraction"] or "").ljust(2, "0")
    basis_points = int(match["whole"]) * BASIS_POINTS_PER_PERCENT + int(fraction or "0")
    if basis_points > BASIS_POINTS_WHOLE:
        raise MoneyInputError(f"The {what} cannot be more than 100.")
    return basis_points


def format_percent(basis_points: int) -> str:
    """1000 -> "10", 250 -> "2.5", 1234 -> "12.34"."""
    whole, fraction = divmod(basis_points, BASIS_POINTS_PER_PERCENT)
    if fraction == 0:
        return str(whole)
    return f"{whole}.{fraction:02d}".rstrip("0")


def percentage_of(amount_pesewas: int, basis_points: int) -> int:
    """``basis_points`` of an amount, rounded half-up: 10% of 1255 -> 126."""
    return round_pesewas(Decimal(amount_pesewas) * basis_points / BASIS_POINTS_WHOLE)

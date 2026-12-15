"""Money and quantity conversion: exact, no floats, half-up rounding (Phase 6)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from backend.app.services.money import (
    MoneyInputError,
    format_amount,
    format_percent,
    parse_amount,
    parse_decimal,
    parse_percent,
    percentage_of,
    round_pesewas,
)


@pytest.mark.parametrize(
    ("text", "pesewas"),
    [
        ("0", 0),
        ("0.7", 70),
        ("0.70", 70),
        ("2", 200),
        ("2.00", 200),
        ("12.5", 1250),
        ("0.01", 1),
        (" 4.00 ", 400),
        ("9999999.99", 999_999_999),
    ],
)
def test_amounts_become_exact_pesewas(text: str, pesewas: int) -> None:
    assert parse_amount(text) == pesewas


@pytest.mark.parametrize(
    "text",
    ["", " ", "-1", "+1", "1.234", "0.005", "1,000", "1e3", "1.", ".5", "GH₵1", "١٢", "10000000", "NaN", "inf"],
)
def test_bad_amount_text_is_refused(text: str) -> None:
    with pytest.raises(MoneyInputError):
        parse_amount(text)


@pytest.mark.parametrize("value", [0.7, 1.0, 2, True, None, Decimal("0.70")])
def test_amounts_must_be_text_never_floats(value: object) -> None:
    """0.7 as a float is 0.6999999999999999555...: refused, never rounded silently."""
    with pytest.raises(MoneyInputError):
        parse_amount(value)


@pytest.mark.parametrize(
    ("pesewas", "text"), [(0, "0.00"), (70, "0.70"), (1, "0.01"), (1250, "12.50"), (-1250, "-12.50"), (100000, "1000.00")]
)
def test_format_amount(pesewas: int, text: str) -> None:
    assert format_amount(pesewas) == text
    if pesewas >= 0:
        assert parse_amount(text) == pesewas


def test_format_amount_refuses_floats() -> None:
    with pytest.raises(TypeError):
        format_amount(0.7)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("value", "rounded"),
    [
        (Decimal("0.5"), 1),  # half-up, not banker's rounding (which gives 0)
        (Decimal("1.5"), 2),
        (Decimal("2.5"), 3),  # banker's rounding would give 2
        (Decimal("2.4999"), 2),
        (Decimal("2.5000"), 3),
        (Decimal("0.49"), 0),
        (Decimal("100"), 100),
    ],
)
def test_rounding_is_half_up_to_the_pesewa(value: Decimal, rounded: int) -> None:
    assert round_pesewas(value) == rounded


def test_rounding_refuses_floats() -> None:
    with pytest.raises(TypeError):
        round_pesewas(2.5)  # type: ignore[arg-type]


def test_decimal_quantities() -> None:
    def parse(value: object, places: int = 3) -> Decimal:
        return parse_decimal(value, what="width", max_decimals=places, minimum=Decimal("0.001"), maximum=Decimal(100))

    assert parse("2.5") == Decimal("2.5")
    assert parse("0.001") == Decimal("0.001")
    assert parse(3) == Decimal(3)
    for bad in ("2.0001", "0", "100.001", "-1", "abc", "", 2.5, True):
        with pytest.raises(MoneyInputError):
            parse(bad)
    with pytest.raises(MoneyInputError, match="whole number"):
        parse("2.5", places=0)


@pytest.mark.parametrize(("text", "bp"), [("0", 0), ("10", 1000), ("2.5", 250), ("12.34", 1234), ("100", 10000)])
def test_percentages_become_basis_points(text: str, bp: int) -> None:
    assert parse_percent(text) == bp
    assert parse_percent(format_percent(bp)) == bp


@pytest.mark.parametrize("text", ["100.01", "101", "-1", "1.234", "ten", ""])
def test_bad_percentages_are_refused(text: str) -> None:
    with pytest.raises(MoneyInputError):
        parse_percent(text)


def test_percentage_of_rounds_half_up() -> None:
    assert percentage_of(1255, 1000) == 126  # 125.5 -> 126
    assert percentage_of(1254, 1000) == 125  # 125.4 -> 125
    assert percentage_of(1000, 1250) == 125  # 12.5 % of GH₵10.00
    assert percentage_of(0, 1000) == 0

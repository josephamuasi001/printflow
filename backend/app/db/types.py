"""Custom column types that enforce PrintFlow's data conventions.

SQLite is very permissive: it will happily store a float in an "integer"
column or a time without a timezone. These types reject such values in Python
before they reach the database, so mistakes surface as errors in tests instead
of as wrong totals or confusing times in production.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Integer, String, Uuid
from sqlalchemy.engine import Dialect
from sqlalchemy.types import TypeDecorator

# --- Identifiers -----------------------------------------------------------


def new_id() -> uuid.UUID:
    """A new UUIDv7: unique across computers and ordered by creation time.

    Time ordering keeps new rows at the end of SQLite's primary-key index,
    which is faster than the random order of UUIDv4.
    """
    return uuid.uuid7()


# SQLAlchemy's portable UUID type. On SQLite it is stored as 32 hex characters.
UUIDType = Uuid(as_uuid=True)


# --- Timestamps ------------------------------------------------------------

# "YYYY-MM-DD HH:MM:SS.ffffff": fixed width, so text order == time order.
_TIMESTAMP_LENGTH = 26


class UTCDateTime(TypeDecorator[datetime]):
    """A timestamp stored as fixed-width UTC text and returned as aware UTC.

    Writing a datetime *without* a timezone raises an error: the code must say
    which timezone it means. Any timezone is accepted and converted to UTC.
    """

    impl = String(_TIMESTAMP_LENGTH)
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Dialect) -> str | None:
        if value is None:
            return None
        if not isinstance(value, datetime):
            raise TypeError(f"UTCDateTime expects a datetime, got {type(value).__name__}")
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("UTCDateTime refuses naive datetimes; use backend.app.db.clock.utc_now()")
        utc = value.astimezone(UTC).replace(tzinfo=None)
        # isoformat always zero-pads the year to 4 digits (strftime may not).
        return utc.isoformat(sep=" ", timespec="microseconds")

    def process_result_value(self, value: Any, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        return datetime.fromisoformat(value).replace(tzinfo=UTC)


# --- Money -----------------------------------------------------------------


class Pesewas(TypeDecorator[int]):
    """An amount of money in Ghana pesewas (GH₵1.00 == 100).

    Only Python ``int`` is accepted. Floats are rejected because binary floats
    cannot represent amounts like 0.10 exactly; ``bool`` is rejected because it
    is technically an int in Python but is never a valid amount; ``Decimal`` is
    rejected so that conversion from cedis happens explicitly, in one place,
    with a deliberate rounding rule.
    """

    impl = Integer
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Dialect) -> int | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f"Pesewas expects an int number of pesewas, got {type(value).__name__}")
        return value

    def process_result_value(self, value: Any, dialect: Dialect) -> int | None:
        return None if value is None else int(value)

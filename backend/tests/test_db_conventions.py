"""Shared model conventions: IDs, UTC timestamps, money, archiving, naming.

These tests use their own declarative base so the test tables never become
part of PrintFlow's real schema (and never appear in migrations).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import CheckConstraint, ForeignKey, MetaData, String, UniqueConstraint, exc, select, text, update
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.schema import CreateTable

from backend.app.db import clock
from backend.app.db.base import NAMING_CONVENTION, Base
from backend.app.db.mixins import ArchivableMixin, TimestampMixin, UUIDPrimaryKeyMixin
from backend.app.db.session import Database
from backend.app.db.types import Pesewas, UTCDateTime


class ConventionBase(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class Item(UUIDPrimaryKeyMixin, TimestampMixin, ArchivableMixin, ConventionBase):
    __tablename__ = "item"
    __table_args__ = (
        UniqueConstraint("code"),
        CheckConstraint("price >= 0", name="price_not_negative"),
    )
    code: Mapped[str] = mapped_column(String(20))
    price: Mapped[int] = mapped_column(Pesewas, default=0)
    happened_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


class ItemNote(UUIDPrimaryKeyMixin, ConventionBase):
    __tablename__ = "item_note"
    item_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("item.id", ondelete="RESTRICT"), index=True)


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    db = Database(tmp_path / "conventions.db")
    ConventionBase.metadata.create_all(db.engine)
    yield db
    db.close()


@pytest.fixture
def frozen_clock(monkeypatch: pytest.MonkeyPatch) -> list[datetime]:
    """Replace clock.utc_now; tests advance time by changing now[0]."""
    now = [datetime(2026, 12, 14, 9, 0, 0, tzinfo=UTC)]
    monkeypatch.setattr(clock, "utc_now", lambda: now[0])
    return now


def _add(database: Database, **values: object) -> Item:
    with database.transaction() as session:
        item = Item(code=values.pop("code", "A1"), **values)
        session.add(item)
    return item


# --- the real schema -----------------------------------------------------------


def test_real_schema_has_only_the_reviewed_tables() -> None:
    """Phase 3 created app_metadata; Phase 4 added employees, sessions and the
    audit log; Phase 5 adds customers (M1) and orders (M2); Phase 6 M1 adds the
    service catalogue and versioned price lists; Phase 7 M1 adds documents;
    M3 the customer upload portal's requests; Phase 8 print attempts; Phase 9
    payments; Phase 10 cost lists. Phase 12 adds columns only. I-series
    employee photos; T-series printer counters and cash shifts; V-series the
    print watch; A-series the admin money check.
    Update deliberately per phase."""
    import backend.app.models  # noqa: F401  (registers all models)

    assert set(Base.metadata.tables) == {
        "app_metadata",
        "employees",
        "employee_sessions",
        "audit_log",
        "customers",
        "orders",
        "order_lines",
        "order_events",
        "order_adjustments",
        "order_number_sequences",
        "services",
        "service_options",
        "service_choices",
        "service_addons",
        "price_list_versions",
        "price_list_service_terms",
        "price_rates",
        "price_list_taxes",
        "documents",
        "portal_submissions",
        "portal_submission_items",
        "print_attempts",
        "payments",
        "cost_list_versions",
        "cost_list_service_terms",
        "cost_rates",
        "employee_photos",
        "printer_counter_readings",
        "cash_shifts",
        "watched_prints",
        "outside_print_explanations",
        "print_watch_events",
        "money_check_start",
        "money_handovers",
        "money_handover_payments",
        "money_self_checks",
        "money_checks",
        "money_check_items",
    }
    assert Base.metadata.naming_convention == NAMING_CONVENTION


# --- UUIDv7 primary keys ----------------------------------------------------------


def test_ids_are_uuid7_and_time_ordered(database: Database) -> None:
    ids = [_add(database, code=f"C{i}").id for i in range(20)]
    assert all(isinstance(i, uuid.UUID) and i.version == 7 for i in ids)
    assert ids == sorted(ids)


def test_ids_round_trip(database: Database) -> None:
    item = _add(database)
    with database.read() as session:
        assert session.get(Item, item.id) is not None


# --- UTC timestamps ---------------------------------------------------------------


def test_naive_datetime_is_rejected(database: Database) -> None:
    with pytest.raises(exc.StatementError, match="naive"):
        _add(database, happened_at=datetime(2026, 12, 14, 12, 0))


def test_non_datetime_is_rejected(database: Database) -> None:
    with pytest.raises(exc.StatementError, match="expects a datetime"):
        _add(database, happened_at="2026-12-14 12:00")


def test_other_timezones_are_stored_as_utc(database: Database) -> None:
    plus_one = timezone(timedelta(hours=1))
    item = _add(database, happened_at=datetime(2026, 12, 14, 13, 30, tzinfo=plus_one))

    with database.read() as session:
        loaded = session.get(Item, item.id)
        assert loaded is not None
        assert loaded.happened_at == datetime(2026, 12, 14, 12, 30, tzinfo=UTC)
        assert loaded.happened_at.tzinfo is UTC
        raw = session.execute(text("SELECT happened_at FROM item")).scalar_one()
    assert raw == "2026-12-14 12:30:00.000000"


def test_stored_text_sorts_in_time_order(database: Database) -> None:
    times = [
        datetime(2026, 1, 2, 3, 4, 5, 6, tzinfo=UTC),
        datetime(2026, 1, 2, 3, 4, 5, 7, tzinfo=UTC),
        datetime(2026, 11, 1, tzinfo=UTC),
        datetime(999, 1, 1, tzinfo=UTC),  # zero-padded year still sorts first
    ]
    for i, moment in enumerate(times):
        _add(database, code=f"T{i}", happened_at=moment)
    with database.read() as session:
        raw = session.execute(text("SELECT happened_at FROM item ORDER BY happened_at")).scalars().all()
        ordered = session.execute(select(Item.happened_at).order_by(Item.happened_at)).scalars().all()
    assert {len(value) for value in raw} == {26}
    assert ordered == sorted(times)


def test_date_range_query_with_aware_bounds(database: Database) -> None:
    _add(database, code="in", happened_at=datetime(2026, 12, 14, 10, tzinfo=UTC))
    _add(database, code="out", happened_at=datetime(2026, 12, 15, 10, tzinfo=UTC))
    start = datetime(2026, 12, 14, tzinfo=UTC)
    with database.read() as session:
        codes = session.scalars(
            select(Item.code).where(Item.happened_at >= start, Item.happened_at < start + timedelta(days=1))
        ).all()
    assert codes == ["in"]


# --- created_at / updated_at -----------------------------------------------------


def test_timestamps_set_on_insert(database: Database, frozen_clock: list[datetime]) -> None:
    item = _add(database)
    assert item.created_at == item.updated_at == frozen_clock[0]


def test_updated_at_changes_on_orm_update(database: Database, frozen_clock: list[datetime]) -> None:
    item = _add(database)
    created = item.created_at
    frozen_clock[0] += timedelta(minutes=5)

    with database.transaction() as session:
        loaded = session.get(Item, item.id)
        assert loaded is not None
        loaded.code = "B2"

    with database.read() as session:
        loaded = session.get(Item, item.id)
        assert loaded is not None
        assert loaded.created_at == created
        assert loaded.updated_at == created + timedelta(minutes=5)


def test_updated_at_changes_on_update_statement(database: Database, frozen_clock: list[datetime]) -> None:
    item = _add(database)
    frozen_clock[0] += timedelta(hours=1)
    with database.transaction() as session:
        session.execute(update(Item).where(Item.id == item.id).values(code="C3"))
    with database.read() as session:
        loaded = session.get(Item, item.id)
        assert loaded is not None and loaded.updated_at == item.created_at + timedelta(hours=1)


def test_timestamps_are_not_null(database: Database) -> None:
    with pytest.raises(exc.IntegrityError, match="NOT NULL"):
        with database.transaction() as session:
            session.execute(text("INSERT INTO item (id, code, price) VALUES ('x', 'raw', 0)"))


# --- money (pesewas) ----------------------------------------------------------------


@pytest.mark.parametrize("bad", [1.5, True, "150", __import__("decimal").Decimal("1.50")])
def test_pesewas_rejects_non_int(database: Database, bad: object) -> None:
    with pytest.raises(exc.StatementError, match="Pesewas expects an int"):
        _add(database, price=bad)


def test_pesewas_round_trip(database: Database) -> None:
    item = _add(database, price=150)  # GH₵1.50
    with database.read() as session:
        loaded = session.get(Item, item.id)
        assert loaded is not None and loaded.price == 150 and type(loaded.price) is int


def test_check_constraint_blocks_negative_amounts(database: Database) -> None:
    with pytest.raises(exc.IntegrityError, match="CHECK constraint failed: ck_item_price_not_negative"):
        _add(database, price=-1)


# --- archiving -------------------------------------------------------------------------


def test_archive_and_active_filter(database: Database, frozen_clock: list[datetime]) -> None:
    keep = _add(database, code="keep")
    gone = _add(database, code="gone")

    with database.transaction() as session:
        loaded = session.get(Item, gone.id)
        assert loaded is not None
        loaded.archive()
        first_archived_at = loaded.archived_at
        frozen_clock[0] += timedelta(days=1)
        loaded.archive()  # archiving again keeps the original time
        assert loaded.archived_at == first_archived_at

    with database.read() as session:
        active = session.scalars(select(Item.code).where(Item.active())).all()
        everything = session.scalars(select(Item.code)).all()
    assert active == ["keep"]
    assert sorted(everything) == ["gone", "keep"]  # archived, not deleted
    assert keep.is_archived is False

    with database.transaction() as session:
        loaded = session.get(Item, gone.id)
        assert loaded is not None and loaded.is_archived
        loaded.unarchive()
    with database.read() as session:
        assert sorted(session.scalars(select(Item.code).where(Item.active())).all()) == ["gone", "keep"]


def test_referenced_rows_cannot_be_deleted(database: Database) -> None:
    item = _add(database)
    with database.transaction() as session:
        session.add(ItemNote(item_id=item.id))
    with pytest.raises(exc.IntegrityError, match="FOREIGN KEY"):
        with database.transaction() as session:
            session.execute(text("DELETE FROM item"))


# --- naming convention ------------------------------------------------------------------


def test_constraints_get_predictable_names(database: Database) -> None:
    ddl = str(CreateTable(Item.__table__).compile(database.engine)) + str(
        CreateTable(ItemNote.__table__).compile(database.engine)
    )
    for name in (
        "pk_item",
        "uq_item_code",
        "ck_item_price_not_negative",
        "pk_item_note",
        "fk_item_note_item_id_item",
    ):
        assert name in ddl, name
    index_names = {index.name for index in ItemNote.__table__.indexes}
    assert index_names == {"ix_item_note_item_id"}

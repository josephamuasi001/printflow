"""Versioned price lists (Phase 6).

- ``price_list_versions``       one row per version. At most ONE draft exists
                                (partial unique index). Publishing gives the
                                draft the next ``version_no`` and freezes it.
- ``price_rates``               the prices of a version: one row per priced
                                combination, e.g. "A4 + Colour: GH₵2.00 per side".
- ``price_list_service_terms``  per service in a version: which services the
                                version prices, the minimum charge and the
                                minimum billable area.
- ``price_list_taxes``          taxes of a version (none by default; the owner
                                has not enabled VAT, NHIL or GETFund).

Owner's decisions: new work uses the latest published version; a published
version can never change (a price change is a new version), so every past
price stays explainable. Triggers created by migration 0005 refuse to change
or delete a published version and to add, change or delete anything that
belongs to one. Startup and every migration check that the triggers exist.
They are not absolute protection: someone with direct access to the database
file can drop them.

Amounts are whole pesewas (``Pesewas`` refuses floats). A rate's ``selector``
is canonical JSON (sorted keys, no spaces) mapping option keys to choice keys,
e.g. ``{"colour":"colour","paper_size":"a4"}``.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, Index, Integer, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.db.base import Base
from backend.app.db.mixins import TimestampMixin, UUIDPrimaryKeyMixin
from backend.app.db.types import Pesewas, UTCDateTime, UUIDType

DRAFT = "draft"
PUBLISHED = "published"

PRICE_LIST_TRIGGERS: dict[str, frozenset[str]] = {
    "price_list_versions": frozenset(
        {"trg_price_list_versions_published_no_update", "trg_price_list_versions_published_no_delete"}
    ),
    "price_rates": frozenset(
        {"trg_price_rates_published_no_insert", "trg_price_rates_published_no_update", "trg_price_rates_published_no_delete"}
    ),
    "price_list_service_terms": frozenset(
        {
            "trg_price_list_service_terms_published_no_insert",
            "trg_price_list_service_terms_published_no_update",
            "trg_price_list_service_terms_published_no_delete",
        }
    ),
    "price_list_taxes": frozenset(
        {
            "trg_price_list_taxes_published_no_insert",
            "trg_price_list_taxes_published_no_update",
            "trg_price_list_taxes_published_no_delete",
        }
    ),
}

NOTE_MAX_LENGTH = 500
COMPONENT_MAX_LENGTH = 30
SELECTOR_MAX_LENGTH = 1000
RATE_KEY_MAX_LENGTH = 1200
TAX_NAME_MAX_LENGTH = 60


class PriceListVersion(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "price_list_versions"
    __table_args__ = (
        CheckConstraint("status IN ('draft', 'published')", name="status_valid"),
        CheckConstraint(
            "(status = 'draft' AND version_no IS NULL AND published_at IS NULL "
            "AND published_by_employee_id IS NULL) OR "
            "(status = 'published' AND version_no >= 1 AND published_at IS NOT NULL "
            "AND published_by_employee_id IS NOT NULL)",
            name="published_fields",
        ),
        CheckConstraint("revision >= 1", name="revision_positive"),
        # Only one draft at a time (owner's safeguard).
        Index("ix_price_list_versions_single_draft", "status", unique=True, sqlite_where=text("status = 'draft'")),
    )

    status: Mapped[str] = mapped_column(String(20), nullable=False)
    version_no: Mapped[int | None] = mapped_column(Integer, nullable=True, unique=True)
    note: Mapped[str | None] = mapped_column(String(NOTE_MAX_LENGTH), nullable=True)
    based_on_version_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("price_list_versions.id", ondelete="RESTRICT"), nullable=True
    )
    # Rises by one on every change to the draft; publishing must name the
    # revision that was reviewed, so nobody publishes changes they have not seen.
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default=text("1"))
    created_by_employee_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    published_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    published_by_employee_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=True, index=True
    )


class PriceRate(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "price_rates"
    __table_args__ = (
        UniqueConstraint("version_id", "service_id", "rate_key"),
        CheckConstraint("amount_pesewas BETWEEN 0 AND 999999999", name="amount_range"),
        CheckConstraint("json_valid(selector)", name="selector_is_json"),
        CheckConstraint("tier_min IS NULL OR tier_min >= 1", name="tier_min_positive"),
        CheckConstraint(
            "tier_max IS NULL OR (tier_min IS NOT NULL AND tier_max >= tier_min)", name="tier_max_after_min"
        ),
    )

    version_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("price_list_versions.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    service_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("services.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    # What the amount is for: side_rate, sheet_surcharge, unit_rate, tier_rate, ... (engine.py).
    component: Mapped[str] = mapped_column(String(COMPONENT_MAX_LENGTH), nullable=False)
    selector: Mapped[str] = mapped_column(String(SELECTOR_MAX_LENGTH), nullable=False)
    addon_key: Mapped[str | None] = mapped_column(String(40), nullable=True)
    tier_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tier_max: Mapped[int | None] = mapped_column(Integer, nullable=True)
    amount_pesewas: Mapped[int] = mapped_column(Pesewas, nullable=False)
    # component|selector|addon|tier_min: one price per combination.
    rate_key: Mapped[str] = mapped_column(String(RATE_KEY_MAX_LENGTH), nullable=False)


class PriceListServiceTerms(Base):
    __tablename__ = "price_list_service_terms"
    __table_args__ = (
        CheckConstraint("minimum_charge_pesewas BETWEEN 0 AND 999999999", name="minimum_charge_range"),
        CheckConstraint("minimum_area_mm2 BETWEEN 0 AND 100000000", name="minimum_area_range"),
    )

    version_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("price_list_versions.id", ondelete="RESTRICT"), primary_key=True
    )
    service_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("services.id", ondelete="RESTRICT"), primary_key=True, index=True
    )
    minimum_charge_pesewas: Mapped[int] = mapped_column(Pesewas, nullable=False, default=0, server_default=text("0"))
    # Area services: smallest area charged, in square millimetres (0.5 m² = 500000).
    minimum_area_mm2: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))


class PriceListTax(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "price_list_taxes"
    __table_args__ = (
        UniqueConstraint("version_id", "name"),
        CheckConstraint("length(trim(name)) > 0", name="name_not_blank"),
        CheckConstraint("rate_basis_points BETWEEN 1 AND 10000", name="rate_range"),
    )

    version_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("price_list_versions.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(TAX_NAME_MAX_LENGTH), nullable=False)
    # 12.5 % == 1250 basis points. Taxes are added on top (exclusive), not compounded.
    rate_basis_points: Mapped[int] = mapped_column(Integer, nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))


"""Versioned direct unit costs (Phase 10).

Published cost lists and their rates are immutable. Cost snapshots on order
lines retain the version and calculation used when the line was costed.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, Index, Integer, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.db import clock
from backend.app.db.base import Base
from backend.app.db.mixins import TimestampMixin, UUIDPrimaryKeyMixin
from backend.app.db.types import Pesewas, UTCDateTime, UUIDType

DRAFT = "draft"
PUBLISHED = "published"

COST_LIST_TRIGGERS: dict[str, frozenset[str]] = {
    "cost_list_versions": frozenset({"trg_cost_list_versions_published_no_update", "trg_cost_list_versions_published_no_delete"}),
    "cost_rates": frozenset({"trg_cost_rates_published_no_insert", "trg_cost_rates_published_no_update", "trg_cost_rates_published_no_delete"}),
    "cost_list_service_terms": frozenset(
        {
            "trg_cost_list_service_terms_published_no_insert",
            "trg_cost_list_service_terms_published_no_update",
            "trg_cost_list_service_terms_published_no_delete",
        }
    ),
}


def _now() -> datetime:
    return clock.utc_now()


class CostListVersion(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "cost_list_versions"
    __table_args__ = (
        CheckConstraint("status IN ('draft', 'published')", name="status_valid"),
        CheckConstraint(
            "(status = 'draft' AND version_no IS NULL AND published_at IS NULL AND published_by_employee_id IS NULL) OR "
            "(status = 'published' AND version_no >= 1 AND published_at IS NOT NULL AND published_by_employee_id IS NOT NULL)",
            name="published_fields",
        ),
        CheckConstraint("revision >= 1", name="revision_positive"),
        Index("ix_cost_list_versions_single_draft", "status", unique=True, sqlite_where=text("status = 'draft'")),
    )

    status: Mapped[str] = mapped_column(String(20), nullable=False)
    version_no: Mapped[int | None] = mapped_column(Integer, nullable=True, unique=True)
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    based_on_version_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("cost_list_versions.id", ondelete="RESTRICT"), nullable=True
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default=text("1"))
    created_by_employee_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    published_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    published_by_employee_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=True, index=True
    )


class CostRate(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "cost_rates"
    __table_args__ = (
        UniqueConstraint("version_id", "service_id", "rate_key"),
        CheckConstraint("amount_pesewas BETWEEN 0 AND 999999999", name="amount_range"),
        CheckConstraint("json_valid(selector)", name="selector_is_json"),
        CheckConstraint("tier_min IS NULL OR tier_min >= 1", name="tier_min_positive"),
        CheckConstraint("tier_max IS NULL OR (tier_min IS NOT NULL AND tier_max >= tier_min)", name="tier_max_after_min"),
    )

    version_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("cost_list_versions.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    service_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("services.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    component: Mapped[str] = mapped_column(String(30), nullable=False)
    selector: Mapped[str] = mapped_column(String(1000), nullable=False)
    addon_key: Mapped[str | None] = mapped_column(String(40), nullable=True)
    tier_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tier_max: Mapped[int | None] = mapped_column(Integer, nullable=True)
    amount_pesewas: Mapped[int] = mapped_column(Pesewas, nullable=False)
    rate_key: Mapped[str] = mapped_column(String(1200), nullable=False)


class CostListServiceTerms(Base):
    __tablename__ = "cost_list_service_terms"
    __table_args__ = (
        CheckConstraint("minimum_charge_pesewas BETWEEN 0 AND 999999999", name="minimum_charge_range"),
        CheckConstraint("minimum_area_mm2 BETWEEN 0 AND 100000000", name="minimum_area_range"),
    )

    version_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("cost_list_versions.id", ondelete="RESTRICT"), primary_key=True
    )
    service_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("services.id", ondelete="RESTRICT"), primary_key=True, index=True
    )
    minimum_charge_pesewas: Mapped[int] = mapped_column(Pesewas, nullable=False, default=0, server_default=text("0"))
    minimum_area_mm2: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))



"""Service catalogue: what Faya Consult sells, and the choices staff pick (Phase 6).

- ``services``         one row per service (A4/A3 printing, scanning, typing,
                       binding, banners, academic packages...). Each has one
                       fixed ``pricing_method`` that decides how its price is
                       calculated (see services/pricing/engine.py).
- ``service_options``  a question staff answer when pricing the service, e.g.
                       "Paper size", "Complexity", "Material".
- ``service_choices``  the answers, e.g. "A4", "Plain text", "Flex/PVC".
- ``service_addons``   optional extras charged on top, e.g. eyelets (per
                       item), hemming (per metre), graphic design (flat fee).

Prices are NOT stored here: they live in versioned price lists
(models/price_list.py), which refer to options, choices and add-ons by their
``key``. Keys are generated once and can never change, and options, choices
and add-ons are archived instead of deleted, so every old price list can
still be explained. Triggers enforce this (created by migration 0005; startup
and every migration check that they exist). As with the audit log, triggers
are not absolute protection: someone with direct access to the database file
can drop them.

No services, choices or prices are created by migrations: the owner enters
them (owner's decision: no provisional prices in the production database).
"""

from __future__ import annotations

import uuid

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.db.base import Base
from backend.app.db.mixins import ArchivableMixin, TimestampMixin, UUIDPrimaryKeyMixin
from backend.app.db.types import UUIDType

CATALOGUE_TRIGGERS: dict[str, frozenset[str]] = {
    "services": frozenset({"trg_services_no_delete", "trg_services_method_fixed"}),
    "service_options": frozenset({"trg_service_options_no_delete", "trg_service_options_key_fixed"}),
    "service_choices": frozenset({"trg_service_choices_no_delete", "trg_service_choices_key_fixed"}),
    "service_addons": frozenset({"trg_service_addons_no_delete", "trg_service_addons_key_fixed"}),
}

# --- pricing methods -------------------------------------------------------------------
PRINTING = "printing"  # per printed side + paper-stock surcharge per sheet
PER_UNIT = "per_unit"  # rate x quantity (pages scanned, pages typed, sheets laminated...)
TIERED = "tiered"  # per document, rate chosen by page-count tier (binding)
AREA = "area"  # per square metre with a minimum billable area (banners)
PACKAGE = "package"  # one price for a named package (academic packages)
PRICING_METHODS = (PRINTING, PER_UNIT, TIERED, AREA, PACKAGE)

CATEGORIES = ("printing", "scanning", "typing", "editing", "binding", "lamination", "banner", "academic", "other")

# --- system options (created automatically, cannot be archived) -------------------------
PAPER_SIZE = "paper_size"
COLOUR = "colour"
PAPER_STOCK = "paper_stock"
PACKAGE_OPTION = "package"
# The two colour modes match order_lines.colour_mode (Phase 5).
COLOUR_CHOICES = (("black_white", "Black and white"), ("colour", "Colour"))

ADDON_FLAT = "flat"  # once per line, e.g. graphic design
ADDON_PER_ITEM = "per_item"  # count, e.g. eyelets
ADDON_PER_METRE = "per_metre"  # metres, e.g. hemming
ADDON_BASES = (ADDON_FLAT, ADDON_PER_ITEM, ADDON_PER_METRE)

NAME_MAX_LENGTH = 100
LABEL_MAX_LENGTH = 100
KEY_MAX_LENGTH = 40
UNIT_LABEL_MAX_LENGTH = 30
DESCRIPTION_MAX_LENGTH = 500
MAX_QUANTITY_DECIMALS = 2
# Custom paper sizes: 10 mm to 5 m on each side.
MIN_DIMENSION_MM = 10
MAX_DIMENSION_MM = 5000

_KEY_CHECK = "length({col}) BETWEEN 1 AND 40 AND {col} NOT GLOB '*[^a-z0-9_]*'"


class Service(UUIDPrimaryKeyMixin, TimestampMixin, ArchivableMixin, Base):
    __tablename__ = "services"
    __table_args__ = (
        CheckConstraint("length(trim(name)) > 0", name="name_not_blank"),
        CheckConstraint(
            "category IN ('printing', 'scanning', 'typing', 'editing', 'binding', 'lamination', "
            "'banner', 'academic', 'other')",
            name="category_valid",
        ),
        CheckConstraint(
            "pricing_method IN ('printing', 'per_unit', 'tiered', 'area', 'package')", name="pricing_method_valid"
        ),
        CheckConstraint("quantity_decimals BETWEEN 0 AND 2", name="quantity_decimals_range"),
        CheckConstraint("length(trim(unit_label)) > 0", name="unit_label_not_blank"),
    )

    name: Mapped[str] = mapped_column(String(NAME_MAX_LENGTH), nullable=False)
    # Lower-case copy of the name: two services cannot differ only in case.
    name_key: Mapped[str] = mapped_column(String(NAME_MAX_LENGTH), nullable=False, unique=True)
    category: Mapped[str] = mapped_column(String(20), nullable=False)
    pricing_method: Mapped[str] = mapped_column(String(20), nullable=False)
    # What one unit is called on screen and receipts: "side", "page", "document", "m²"...
    unit_label: Mapped[str] = mapped_column(String(UNIT_LABEL_MAX_LENGTH), nullable=False)
    # Decimal places allowed in the quantity (per-unit services only, e.g. hours).
    quantity_decimals: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    description: Mapped[str | None] = mapped_column(String(DESCRIPTION_MAX_LENGTH), nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    # Phase 7 M3 (migration 0009): customers may choose it on the upload
    # portal. The Owner/Admin ticks each service; nothing is shown until then.
    portal_visible: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("0"))
    created_by_employee_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False, index=True
    )


class ServiceOption(UUIDPrimaryKeyMixin, TimestampMixin, ArchivableMixin, Base):
    __tablename__ = "service_options"
    __table_args__ = (
        UniqueConstraint("service_id", "key"),
        CheckConstraint(_KEY_CHECK.format(col="key"), name="key_format"),
        CheckConstraint("length(trim(label)) > 0", name="label_not_blank"),
        CheckConstraint("NOT (is_system AND archived_at IS NOT NULL)", name="system_not_archived"),
    )

    service_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("services.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    key: Mapped[str] = mapped_column(String(KEY_MAX_LENGTH), nullable=False)
    label: Mapped[str] = mapped_column(String(LABEL_MAX_LENGTH), nullable=False)
    # Created with the service and required by its pricing method.
    is_system: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("0"))
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))


class ServiceChoice(UUIDPrimaryKeyMixin, TimestampMixin, ArchivableMixin, Base):
    __tablename__ = "service_choices"
    __table_args__ = (
        UniqueConstraint("option_id", "key"),
        CheckConstraint(_KEY_CHECK.format(col="key"), name="key_format"),
        CheckConstraint("length(trim(label)) > 0", name="label_not_blank"),
        CheckConstraint("NOT (is_system AND archived_at IS NOT NULL)", name="system_not_archived"),
        # A custom paper size always has both dimensions; other choices have none.
        CheckConstraint(
            "(is_custom_size AND width_mm BETWEEN 10 AND 5000 AND height_mm BETWEEN 10 AND 5000) OR "
            "(NOT is_custom_size AND width_mm IS NULL AND height_mm IS NULL)",
            name="custom_size_dimensions",
        ),
        CheckConstraint("components IS NULL OR json_valid(components)", name="components_is_json"),
    )

    option_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("service_options.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    key: Mapped[str] = mapped_column(String(KEY_MAX_LENGTH), nullable=False)
    label: Mapped[str] = mapped_column(String(LABEL_MAX_LENGTH), nullable=False)
    is_system: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("0"))
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    # Paper sizes: an owner-configured custom size, priced by area.
    is_custom_size: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("0"))
    width_mm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height_mm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Paper stocks: the standard stock (bond) has no surcharge.
    is_standard: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("0"))
    # Packages: JSON list of the named components or milestones it includes.
    components: Mapped[str | None] = mapped_column(Text, nullable=True)


class ServiceAddon(UUIDPrimaryKeyMixin, TimestampMixin, ArchivableMixin, Base):
    __tablename__ = "service_addons"
    __table_args__ = (
        UniqueConstraint("service_id", "key"),
        CheckConstraint(_KEY_CHECK.format(col="key"), name="key_format"),
        CheckConstraint("length(trim(label)) > 0", name="label_not_blank"),
        CheckConstraint("basis IN ('flat', 'per_item', 'per_metre')", name="basis_valid"),
    )

    service_id: Mapped[uuid.UUID] = mapped_column(
        UUIDType, ForeignKey("services.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    key: Mapped[str] = mapped_column(String(KEY_MAX_LENGTH), nullable=False)
    label: Mapped[str] = mapped_column(String(LABEL_MAX_LENGTH), nullable=False)
    basis: Mapped[str] = mapped_column(String(20), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))

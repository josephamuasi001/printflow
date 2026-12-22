"""The shop's own details (S1): who this PrintFlow installation belongs to.

PrintFlow is installed by any print shop; each installation is one shop
(sign-up happens on the PC, no online accounts). These details are what the
app, receipts and (S3) the customer portal show: the shop's name, phone,
location, the Mobile Money number and account name customers pay to, and a
line printed at the foot of receipts.

Stored in ``app_metadata`` (one row per field, keys ``shop.*``), like the
other settings: no migration, and the installation-identity rows stay
protected by their triggers. Only an Owner/Admin (settings.manage) changes
them; every change is audited with the names of the fields that changed,
never their values.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, fields, replace

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.models.app_metadata import AppMetadata
from backend.app.services import audit
from backend.app.services import customers as customer_service
from backend.app.services import orders as order_service

KEY_PREFIX = "shop."
NAME_MIN_LENGTH = 2
NAME_MAX_LENGTH = 80
LOCATION_MAX_LENGTH = 120
MOMO_NAME_MAX_LENGTH = 80
RECEIPT_FOOTER_MAX_LENGTH = 200

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class ShopInputError(ValueError):
    def __init__(self, code: str, message: str, field: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.field = field


@dataclass(frozen=True)
class ShopProfile:
    name: str | None = None
    phone: str | None = None
    location: str | None = None
    momo_number: str | None = None
    momo_name: str | None = None
    receipt_footer: str | None = None
    # D2: the customer page's accent colour, "#RRGGBB" (None: PrintFlow orange).
    portal_colour: str | None = None

    @property
    def is_set_up(self) -> bool:
        """The shop has at least told PrintFlow its name."""
        return self.name is not None


FIELDS = tuple(f.name for f in fields(ShopProfile))


def _key(field: str) -> str:
    return KEY_PREFIX + field


# Before S3 the customer portal kept its own copy of the MoMo details. The
# shop's details are now the only place; an older install's portal values are
# shown here until the shop's details are first saved, which moves them.
LEGACY_MOMO_KEYS = {"momo_number": "portal_momo_number", "momo_name": "portal_momo_name"}


def _legacy_momo(session: Session) -> dict[str, str]:
    rows = session.scalars(select(AppMetadata).where(AppMetadata.key.in_(LEGACY_MOMO_KEYS.values()))).all()
    by_key = {row.key: row.value for row in rows}
    return {field: by_key[key] for field, key in LEGACY_MOMO_KEYS.items() if by_key.get(key)}


def read_profile(session: Session) -> ShopProfile:
    rows = session.scalars(select(AppMetadata).where(AppMetadata.key.in_([_key(f) for f in FIELDS]))).all()
    stored = {row.key.removeprefix(KEY_PREFIX): row.value for row in rows}
    if not stored.get("momo_number"):
        legacy = _legacy_momo(session)
        if legacy.get("momo_number"):
            stored.update(legacy)
    return ShopProfile(**{f: (stored.get(f) or None) for f in FIELDS})


def get_profile(database: Database) -> ShopProfile:
    with database.read() as session:
        return read_profile(session)


# --- validation ------------------------------------------------------------------------------


def _text(value: str | None, field: str, label: str, max_length: int, *, required: bool = False, min_length: int = 1) -> str | None:
    text = " ".join((value or "").split())  # one line, single spaces
    if not text:
        if required:
            raise ShopInputError(f"{field}_required", f"Enter the {label}.", field)
        return None
    if _CONTROL.search(text):
        raise ShopInputError(f"invalid_{field}", f"The {label} contains characters that cannot be used.", field)
    if not min_length <= len(text) <= max_length:
        raise ShopInputError(
            f"invalid_{field}", f"The {label} must be {min_length}-{max_length} characters.", field
        )
    return text


def _phone(value: str | None, field: str, label: str) -> str | None:
    text = (value or "").strip()
    if not text:
        return None
    try:
        phone, _digits = customer_service.normalise_phone(text)
    except customer_service.InvalidPhoneError as error:
        raise ShopInputError(f"invalid_{field}", f"The {label}: {error}", field) from None
    return phone


def clean_profile(
    *,
    name: str | None,
    phone: str | None = None,
    location: str | None = None,
    momo_number: str | None = None,
    momo_name: str | None = None,
    receipt_footer: str | None = None,
    portal_colour: str | None = None,
) -> ShopProfile:
    """Checked, tidied details; the name is required, everything else optional."""
    profile = ShopProfile(
        name=_text(name, "name", "shop's name", NAME_MAX_LENGTH, required=True, min_length=NAME_MIN_LENGTH),
        phone=_phone(phone, "phone", "shop's phone number"),
        location=_text(location, "location", "location", LOCATION_MAX_LENGTH),
        receipt_footer=_text(receipt_footer, "receipt_footer", "receipt message", RECEIPT_FOOTER_MAX_LENGTH),
        portal_colour=clean_colour(portal_colour),
    )
    number, account = clean_momo(momo_number, momo_name)
    return replace(profile, momo_number=number, momo_name=account)


_COLOUR = re.compile(r"#[0-9a-fA-F]{6}")
DEFAULT_PORTAL_COLOUR = "#EA580C"  # PrintFlow orange (D2)
MIN_CONTRAST_WITH_WHITE = 3.0  # white button text stays readable (WCAG large/bold text)


def _luminance(colour: str) -> float:
    def channel(hex_pair: str) -> float:
        value = int(hex_pair, 16) / 255
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4

    r, g, b = (channel(colour[i : i + 2]) for i in (1, 3, 5))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_with_white(colour: str) -> float:
    return 1.05 / (_luminance(colour) + 0.05)


def clean_colour(raw: str | None) -> str | None:
    """D2: "#RRGGBB" dark enough for white text on it, or None (PrintFlow orange)."""
    text = (raw or "").strip()
    if not text:
        return None
    if not _COLOUR.fullmatch(text):
        raise ShopInputError("invalid_portal_colour", "Choose a colour such as #EA580C.", "portal_colour")
    if contrast_with_white(text) < MIN_CONTRAST_WITH_WHITE:
        raise ShopInputError(
            "portal_colour_too_pale",
            "That colour is too pale: white writing on it would be hard to read. Choose a darker one.",
            "portal_colour",
        )
    return text.upper()


def clean_momo(momo_number: str | None, momo_name: str | None) -> tuple[str | None, str | None]:
    """The Mobile Money number and account name, checked; a name needs a number."""
    number = _phone(momo_number, "momo_number", "Mobile Money number")
    name = _text(momo_name, "momo_name", "Mobile Money account name", MOMO_NAME_MAX_LENGTH, min_length=2)
    if name and not number:
        raise ShopInputError(
            "momo_number_required", "Enter the Mobile Money number that goes with the account name.", "momo_number"
        )
    return number, name


# --- writing ---------------------------------------------------------------------------------


def write_profile(session: Session, profile: ShopProfile, previous: ShopProfile) -> list[str]:
    """Store ``profile`` in the caller's transaction; returns the changed fields."""
    now = clock.utc_now()
    changed: list[str] = []
    # Move an older install's portal MoMo details into the shop's details.
    moved: set[str] = set()
    for field, legacy_key in LEGACY_MOMO_KEYS.items():
        row = session.get(AppMetadata, legacy_key)
        if row is not None:
            session.delete(row)
            moved.add(field)
    for field in FIELDS:
        new, old = getattr(profile, field), getattr(previous, field)
        if new == old and field not in moved:
            continue
        if new != old:
            changed.append(field)
        key = _key(field)
        if new is None:
            row = session.get(AppMetadata, key)
            if row is not None:
                session.delete(row)
        else:
            session.execute(
                sqlite_insert(AppMetadata)
                .values(key=key, value=new, created_at=now, updated_at=now)
                .on_conflict_do_update(index_elements=["key"], set_={"value": new, "updated_at": now})
            )
    return changed


def update_profile(database: Database, actor: AuthContext, profile: ShopProfile) -> ShopProfile:
    """Owner/Admin: save the shop's details (already cleaned by ``clean_profile``)."""
    with database.transaction() as session:
        employee, _permissions = order_service._fresh_actor(session, actor, Permission.SETTINGS_MANAGE)
        previous = read_profile(session)
        changed = write_profile(session, profile, previous)
        if changed:
            audit.record(
                session,
                action="settings.shop_profile_changed",
                outcome="success",
                actor_employee_id=employee.id,
                target_type="setting",
                target_id="shop",
                # Field names only: the values are on the Settings page.
                details={"changed": ",".join(changed), "first_time": not previous.is_set_up},
            )
        session.flush()
        return replace(profile)

"""Pricing settings (Phase 6 foundation), stored in app_metadata.

- ``cashier_discount_limit_bp``: the largest discount a cashier may give on
  their own, in basis points (10 % == 1000). Owner's decision: 10 % by
  default, changeable by an Owner/Admin. Discounts themselves (with a
  required reason, and an Owner/Admin signing in to approve larger ones)
  arrive in Milestone 2; this only stores the limit.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.models.app_metadata import AppMetadata
from backend.app.services import audit
from backend.app.services.money import BASIS_POINTS_WHOLE
from backend.app.services.pricing.common import PricingRuleError, fresh_actor

CASHIER_DISCOUNT_LIMIT_KEY = "cashier_discount_limit_bp"
DEFAULT_CASHIER_DISCOUNT_LIMIT_BP = 1000  # 10 % (owner's decision)


@dataclass(frozen=True)
class PricingSettings:
    cashier_discount_limit_bp: int


def read_cashier_limit(session: Session) -> int:
    stored = session.get(AppMetadata, CASHIER_DISCOUNT_LIMIT_KEY)
    if stored is None:
        return DEFAULT_CASHIER_DISCOUNT_LIMIT_BP
    try:
        value = int(stored.value)
    except ValueError:
        return DEFAULT_CASHIER_DISCOUNT_LIMIT_BP
    # A damaged value falls back to the safe default rather than to "no limit".
    return value if 0 <= value <= BASIS_POINTS_WHOLE else DEFAULT_CASHIER_DISCOUNT_LIMIT_BP


def get_settings(database: Database) -> PricingSettings:
    with database.read() as session:
        return PricingSettings(cashier_discount_limit_bp=read_cashier_limit(session))


def set_cashier_discount_limit(database: Database, actor: AuthContext, basis_points: int) -> PricingSettings:
    if isinstance(basis_points, bool) or not 0 <= basis_points <= BASIS_POINTS_WHOLE:
        raise PricingRuleError("invalid_discount_limit", "The limit must be from 0 to 100 percent.")
    with database.transaction() as session:
        employee = fresh_actor(session, actor, Permission.PRICING_MANAGE)
        previous = read_cashier_limit(session)
        if basis_points != previous:
            now = clock.utc_now()
            session.execute(
                sqlite_insert(AppMetadata)
                .values(key=CASHIER_DISCOUNT_LIMIT_KEY, value=str(basis_points), created_at=now, updated_at=now)
                .on_conflict_do_update(index_elements=["key"], set_={"value": str(basis_points), "updated_at": now})
            )
            audit.record(
                session,
                action="settings.pricing_changed",
                outcome="success",
                actor_employee_id=employee.id,
                target_type="setting",
                target_id=CASHIER_DISCOUNT_LIMIT_KEY,
                details={"previous_basis_points": previous, "new_basis_points": basis_points},
            )
        return PricingSettings(cashier_discount_limit_bp=basis_points)

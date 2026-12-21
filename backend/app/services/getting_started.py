"""The owner's getting-started list on the dashboard (S4).

What a new shop still has to do before PrintFlow is fully useful, worked
out from the shop's real data every time (nothing is ticked by hand):

- ``shop``    the shop's name is saved (Settings -> Shop details);
- ``prices``  a price list is published, so orders can be priced;
- ``momo``    (optional) the MoMo number and account name customers pay to;
- ``staff``   (optional) at least one other active employee;
- ``portal``  (optional) customers can order from their phones.

The Owner/Admin may hide the list; that choice is kept in ``app_metadata``
(``getting_started_hidden``) and audited. Only settings.manage sees it.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.db import clock
from backend.app.db.session import Database
from backend.app.models.app_metadata import AppMetadata
from backend.app.models.employee import Employee
from backend.app.models.price_list import DRAFT, PUBLISHED, PriceListVersion
from backend.app.services import audit
from backend.app.services import orders as order_service
from backend.app.services import shop as shop_service
from backend.app.services.portal import settings as portal_settings

HIDDEN_KEY = "getting_started_hidden"


@dataclass(frozen=True)
class Step:
    key: str
    done: bool
    optional: bool


@dataclass(frozen=True)
class GettingStarted:
    steps: tuple[Step, ...]
    hidden: bool
    # A draft price list exists but nothing is published yet.
    prices_drafted: bool

    @property
    def complete(self) -> bool:
        return all(step.done for step in self.steps)


def _read(session: Session, portal_ready: bool) -> GettingStarted:
    profile = shop_service.read_profile(session)
    statuses = session.execute(select(PriceListVersion.status).distinct()).scalars().all()
    published = PUBLISHED in statuses
    staff = session.scalar(select(func.count()).select_from(Employee).where(Employee.archived_at.is_(None))) or 0
    hidden = session.get(AppMetadata, HIDDEN_KEY) is not None
    return GettingStarted(
        steps=(
            Step("shop", profile.is_set_up, optional=False),
            Step("prices", published, optional=False),
            Step("momo", bool(profile.momo_number and profile.momo_name), optional=True),
            Step("staff", staff > 1, optional=True),
            Step("portal", portal_ready, optional=True),
        ),
        hidden=hidden,
        prices_drafted=not published and DRAFT in statuses,
    )


def _portal_ready(database: Database) -> bool:
    if not portal_settings.get_settings(database).enabled:
        return False
    return portal_settings.ordering_problem(database) is None


def get_status(database: Database) -> GettingStarted:
    portal_ready = _portal_ready(database)
    with database.read() as session:
        return _read(session, portal_ready)


def set_hidden(database: Database, actor: AuthContext, hidden: bool) -> GettingStarted:
    portal_ready = _portal_ready(database)
    with database.transaction() as session:
        employee, _permissions = order_service._fresh_actor(session, actor, Permission.SETTINGS_MANAGE)
        row = session.get(AppMetadata, HIDDEN_KEY)
        if hidden and row is None:
            now = clock.utc_now()
            session.execute(
                sqlite_insert(AppMetadata)
                .values(key=HIDDEN_KEY, value="1", created_at=now, updated_at=now)
                .on_conflict_do_nothing(index_elements=["key"])
            )
        elif not hidden and row is not None:
            session.delete(row)
        else:
            return _read(session, portal_ready)  # nothing changed, nothing audited
        audit.record(
            session,
            action="settings.getting_started_hidden",
            outcome="success",
            actor_employee_id=employee.id,
            target_type="setting",
            target_id=HIDDEN_KEY,
            details={"hidden": hidden},
        )
        session.flush()
        return _read(session, portal_ready)

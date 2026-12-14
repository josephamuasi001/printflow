"""Database models.

Every model module must be imported here so that its table is registered on
Base.metadata. Alembic compares that metadata with the migrations
(``alembic check``) to catch models and migrations drifting apart.
"""

from backend.app.models.app_metadata import PROTECTION_TRIGGERS, AppMetadata
from backend.app.models.audit_log import AUDIT_LOG_TRIGGERS, AuditLog
from backend.app.models.customer import Customer
from backend.app.models.employee import Employee
from backend.app.models.employee_session import EmployeeSession

# Tables whose integrity depends on SQLite triggers. Every migration (before
# it commits) and every startup (readiness check) verifies that each table
# present still has all of its triggers; batch-mode table rebuilds drop them.
PROTECTED_TABLE_TRIGGERS: dict[str, frozenset[str]] = {
    "app_metadata": PROTECTION_TRIGGERS,
    "audit_log": AUDIT_LOG_TRIGGERS,
}

__all__ = ["PROTECTED_TABLE_TRIGGERS", "AppMetadata", "AuditLog", "Customer", "Employee", "EmployeeSession"]

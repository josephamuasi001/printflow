"""Database models.

Every model module must be imported here so that its table is registered on
Base.metadata. Alembic compares that metadata with the migrations
(``alembic check``) to catch models and migrations drifting apart.
"""

from backend.app.models.app_metadata import PROTECTION_TRIGGERS, AppMetadata
from backend.app.models.audit_log import AUDIT_LOG_TRIGGERS, AuditLog
from backend.app.models.cash_shift import CASH_SHIFT_TRIGGERS, CashShift
from backend.app.models.customer import Customer
from backend.app.models.cost_list import COST_LIST_TRIGGERS, CostListServiceTerms, CostListVersion, CostRate
from backend.app.models.document import DOCUMENT_TRIGGERS, Document
from backend.app.models.employee import Employee
from backend.app.models.employee_photo import EmployeePhoto
from backend.app.models.employee_session import EmployeeSession
from backend.app.models.money_check import (
    MONEY_CHECK_TRIGGERS,
    MoneyCheck,
    MoneyCheckItem,
    MoneyCheckStart,
    MoneyHandover,
    MoneyHandoverPayment,
    MoneySelfCheck,
)
from backend.app.models.order import ORDER_TRIGGERS, Order
from backend.app.models.order_adjustment import ORDER_ADJUSTMENT_TRIGGERS, OrderAdjustment
from backend.app.models.order_event import ORDER_EVENT_TRIGGERS, OrderEvent
from backend.app.models.order_line import OrderLine
from backend.app.models.order_number_sequence import OrderNumberSequence
from backend.app.models.payment import PAYMENT_TRIGGERS, Payment
from backend.app.models.portal import PORTAL_TRIGGERS, PortalSubmission, PortalSubmissionItem
from backend.app.models.print_attempt import PRINT_ATTEMPT_TRIGGERS, PrintAttempt
from backend.app.models.printer_counter import PRINTER_COUNTER_TRIGGERS, PrinterCounterReading
from backend.app.models.print_watch import PRINT_WATCH_TRIGGERS, OutsidePrintExplanation, PrintWatchEvent, WatchedPrint
from backend.app.models.price_list import (
    PRICE_LIST_TRIGGERS,
    PriceListServiceTerms,
    PriceListTax,
    PriceListVersion,
    PriceRate,
)
from backend.app.models.service import CATALOGUE_TRIGGERS, Service, ServiceAddon, ServiceChoice, ServiceOption

# Tables whose integrity depends on SQLite triggers. Every migration (before
# it commits) and every startup (readiness check) verifies that each table
# present still has all of its triggers; batch-mode table rebuilds drop them.
PROTECTED_TABLE_TRIGGERS: dict[str, frozenset[str]] = {
    "app_metadata": PROTECTION_TRIGGERS,
    "audit_log": AUDIT_LOG_TRIGGERS,
    "order_events": ORDER_EVENT_TRIGGERS,
    # C2 (0015): only unpaid orders are deleted, and a deletion is final.
    "orders": ORDER_TRIGGERS,
    # Phase 6: catalogue keys never change and catalogue rows are archived,
    # not deleted; published price lists can never change.
    **CATALOGUE_TRIGGERS,
    **PRICE_LIST_TRIGGERS,
    # Adjustments can only be voided, never changed or deleted.
    "order_adjustments": ORDER_ADJUSTMENT_TRIGGERS,
    # Phase 7: documents are removed, never deleted, and their facts
    # (type, size, fingerprint, storage place) never change.
    "documents": DOCUMENT_TRIGGERS,
    # Phase 7 M3: portal requests are never deleted; what a customer sent
    # cannot change after submission and a decision is final.
    **PORTAL_TRIGGERS,
    "print_attempts": PRINT_ATTEMPT_TRIGGERS,
    # Phase 9: payments are append-only; corrections happen outside the ledger.
    "payments": PAYMENT_TRIGGERS,
    "cash_shifts": CASH_SHIFT_TRIGGERS,
    "printer_counter_readings": PRINTER_COUNTER_TRIGGERS,
    # V-series: every print the watch saw, explanations and watch events are
    # never changed or deleted.
    **PRINT_WATCH_TRIGGERS,
    # A-series: hand-overs and the admin's money checks are never changed or deleted.
    **MONEY_CHECK_TRIGGERS,
    # Phase 10: published internal cost lists are immutable.
    **COST_LIST_TRIGGERS,
}

__all__ = [
    "PROTECTED_TABLE_TRIGGERS",
    "AppMetadata",
    "AuditLog",
    "CashShift",
    "Customer",
    "CostListServiceTerms",
    "CostListVersion",
    "CostRate",
    "Document",
    "Employee",
    "EmployeePhoto",
    "MoneyCheck",
    "MoneyCheckItem",
    "MoneyCheckStart",
    "MoneyHandover",
    "MoneyHandoverPayment",
    "MoneySelfCheck",
    "EmployeeSession",
    "Order",
    "OrderAdjustment",
    "OrderEvent",
    "OrderLine",
    "OrderNumberSequence",
    "Payment",
    "PortalSubmission",
    "PortalSubmissionItem",
    "PrintAttempt",
    "PrinterCounterReading",
    "OutsidePrintExplanation",
    "PrintWatchEvent",
    "WatchedPrint",
    "PriceListServiceTerms",
    "PriceListTax",
    "PriceListVersion",
    "PriceRate",
    "Service",
    "ServiceAddon",
    "ServiceChoice",
    "ServiceOption",
]

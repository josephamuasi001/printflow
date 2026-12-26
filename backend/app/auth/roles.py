"""Roles and permissions: the single, central mapping.

Every API route that needs more than "signed in" names one ``Permission``
(see dependencies.require). Which roles hold which permissions is decided
ONLY by ``ROLE_PERMISSIONS`` below; nothing else in the backend checks role
names. The frontend receives the resulting permission list purely to decide
what to display; the backend checks again on every request.

Agreed boundaries (Phase 4 review):

- Owner/Admin: full access.
- Cashier/Front desk: customers, orders, payments, receipts, viewing prices
  and printing (without document upload or removal). No discounts, no
  cancelling or deleting orders (owner's decision, T1 anti-theft).
- Operator: documents, print queue, printing, viewing orders.

Not every print shop has this staff structure. Changing it means editing
``ROLE_PERMISSIONS`` (and, for a new role, the CHECK constraint on
employees.role through a migration).

Permissions for features built in later phases are declared now so the
mapping can be reviewed as a whole; routes using them arrive in those phases.
"""

from __future__ import annotations

from enum import StrEnum


class Role(StrEnum):
    ADMIN = "admin"
    CASHIER = "cashier"
    OPERATOR = "operator"


ROLE_LABELS: dict[Role, str] = {
    Role.ADMIN: "Owner/Admin",
    Role.CASHIER: "Cashier/Front desk",
    Role.OPERATOR: "Operator",
}


class Permission(StrEnum):
    # Owner/Admin only
    EMPLOYEES_MANAGE = "employees.manage"
    SETTINGS_MANAGE = "settings.manage"
    PRICING_MANAGE = "pricing.manage"
    REPORTS_VIEW = "reports.view"
    BACKUPS_MANAGE = "backups.manage"
    AUDIT_VIEW = "audit.view"
    # V-series print watch (owner's decision: Owner/Admin only, the list holds
    # customers' file names). View: outside prints, gaps and interference,
    # and the one-time Windows setup. Explain: say once what an outside print
    # was (shop use, test page, an order, other).
    PRINT_WATCH_VIEW = "print_watch.view"
    PRINT_WATCH_EXPLAIN = "print_watch.explain"
    # A-series admin money check (owner's decision): staff money stays
    # "awaiting admin check" until the Owner/Admin has counted the cash and
    # checked Mobile Money / bank against the statement. Hand over: give your
    # day's money (drawer, MoMo, bank) to the admin, without counting it.
    # Check: count, tick off, accept (Owner/Admin only).
    MONEY_HAND_OVER = "money.hand_over"
    MONEY_CHECK = "money.check"
    # Front desk
    CUSTOMERS_VIEW = "customers.view"
    CUSTOMERS_MANAGE = "customers.manage"
    ORDERS_MANAGE = "orders.manage"
    PAYMENTS_RECORD = "payments.record"
    RECEIPTS_ISSUE = "receipts.issue"
    ORDERS_CANCEL = "orders.cancel"
    # See the service catalogue and current prices, and calculate prices
    # (Phase 6). Changing them is pricing.manage (Owner/Admin only).
    PRICING_VIEW = "pricing.view"
    # Discounts and surcharges on orders (Phase 6). With orders.adjust alone:
    # percentage discounts up to the cashier limit (owner's decision: 10 %,
    # configurable). orders.adjust_unlimited (Owner/Admin): any amount, fixed
    # amounts and surcharges, and approving a cashier's larger adjustment.
    ORDERS_ADJUST = "orders.adjust"
    ORDERS_ADJUST_UNLIMITED = "orders.adjust_unlimited"
    # Without this, orders.view shows OPEN orders only (owner's decision for
    # operators: all open orders). With it: also collected and cancelled
    # orders, and customers' order histories.
    ORDERS_VIEW_ALL = "orders.view_all"
    # T1 (owner's decision, anti-theft): once a file of an order was sent to
    # a printer, its lines (prices, copies, services) are locked. Only holders
    # of this permission (Owner/Admin) may still change or remove them, and
    # always with a reason, audited.
    ORDERS_CORRECT_PRINTED = "orders.correct_printed"
    # Shared by front desk and operators.
    ORDERS_VIEW = "orders.view"
    # Move an order between received, in progress and ready for pickup.
    ORDERS_UPDATE_STATUS = "orders.update_status"
    # Documents (Phase 7). View: see an order's documents and their files
    # (only for orders the employee can see). Manage: upload and remove.
    DOCUMENTS_VIEW = "documents.view"
    # Customer upload portal (Phase 7 M3). Review: see customers' requests
    # and their files, accept (creates the order) or reject. Manage: turn the
    # portal on or off, its address and access key, which services it offers.
    PORTAL_REVIEW = "portal.review"
    PORTAL_MANAGE = "portal.manage"
    # Show the portal's QR code and whether it is working (owner's decision:
    # operators too, so any staff member can show it to a customer). It does
    # not show customers' requests.
    PORTAL_QR = "portal.qr"
    # T3 (owner's decision): attach a file to an order line, e.g. from a
    # customer's pen drive. Without documents.manage (cashiers): only to desk
    # orders the employee made themselves. Removing files stays
    # documents.manage.
    DOCUMENTS_ATTACH = "documents.attach"
    # Production
    DOCUMENTS_MANAGE = "documents.manage"
    PRINT_QUEUE_MANAGE = "print_queue.manage"
    PRINTING_RUN = "printing.run"


ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.ADMIN: frozenset(Permission),
    Role.CASHIER: frozenset(
        {
            Permission.CUSTOMERS_VIEW,
            Permission.CUSTOMERS_MANAGE,
            Permission.ORDERS_VIEW,
            Permission.ORDERS_VIEW_ALL,
            Permission.ORDERS_MANAGE,
            Permission.ORDERS_UPDATE_STATUS,
            # T1 (owner's decision): no orders.cancel (cancel and delete are
            # Owner/Admin only) and no orders.adjust (no staff discounts).
            Permission.PAYMENTS_RECORD,
            Permission.RECEIPTS_ISSUE,
            # A-series: hand the day's money to the Owner/Admin (no counting, no checking).
            Permission.MONEY_HAND_OVER,
            Permission.PRICING_VIEW,
            # Phase 7: see documents. Uploading (documents.manage) stays
            # separate from Phase 8 printing and is not granted.
            Permission.DOCUMENTS_VIEW,
            # T3: attach files (pen drive) to desk orders they made; no removing.
            Permission.DOCUMENTS_ATTACH,
            # Phase 7 M3 (owner's decision): cashiers review portal requests.
            Permission.PORTAL_REVIEW,
            Permission.PORTAL_QR,
            Permission.PRINTING_RUN,
        }
    ),
    Role.OPERATOR: frozenset(
        {
            Permission.ORDERS_VIEW,
            Permission.ORDERS_UPDATE_STATUS,
            Permission.DOCUMENTS_VIEW,
            Permission.DOCUMENTS_ATTACH,
            Permission.DOCUMENTS_MANAGE,
            Permission.PRINT_QUEUE_MANAGE,
            Permission.PRINTING_RUN,
            # Show customers the portal's QR code (no requests, no settings).
            Permission.PORTAL_QR,
        }
    ),
}


def permissions_for(role: str) -> frozenset[Permission]:
    """Permissions of a role. An unknown role gets none (fail closed)."""
    try:
        return ROLE_PERMISSIONS[Role(role)]
    except ValueError:
        return frozenset()


def has_permission(role: str, permission: Permission) -> bool:
    return permission in permissions_for(role)

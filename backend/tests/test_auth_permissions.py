"""Access control: every route is marked, the role matrix, enforcement."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute, iter_route_contexts
from fastapi.testclient import TestClient

from backend.app.auth.dependencies import AccessRule, access_rule_of, authenticated, require
from backend.app.auth.roles import ROLE_PERMISSIONS, Permission, Role, permissions_for
from backend.app.auth.sessions import AuthContext
from backend.app.core.config import Settings
from backend.app.db.session import Database
from backend.app.main import create_app
from backend.app.models.employee import ROLE_VALUES
from backend.tests.auth_helpers import (
    OWNER_PASSWORD,
    OWNER_USERNAME,
    STAFF_PASSWORD,
    add_employee,
    audit_rows,
    details_of,
    login_token,
    session_headers,
    setup_owner,
)
from backend.tests.conftest import AUTH_HEADERS, TEST_BASE_URL, TEST_PORT, TEST_TOKEN

# --- every route declares exactly one access rule ------------------------------------


def _rules(dependant: Dependant) -> list[AccessRule]:
    found: list[AccessRule] = []
    for sub in dependant.dependencies:
        rule = access_rule_of(sub.call)
        if rule is not None:
            found.append(rule)
        found.extend(_rules(sub))
    return found


def _effective_routes(app: FastAPI) -> list[tuple[set[str], str, Dependant]]:
    """Every route as FastAPI serves it, with included routers flattened and
    router-level dependencies merged in (FastAPI 0.168 keeps included routers
    as wrappers, so app.routes alone is not the full list)."""
    found = []
    for context in iter_route_contexts(app.routes):
        original = context.original_route
        assert isinstance(original, APIRoute), f"unexpected route type {type(original).__name__}: {original}"
        dependant = getattr(context, "dependant", None) or original.dependant
        found.append((set(context.methods or ()), str(context.path), dependant))
    return found


def test_every_route_has_exactly_one_access_marker(settings: Settings) -> None:
    app = create_app(settings, token=TEST_TOKEN, port=TEST_PORT)
    routes = _effective_routes(app)
    for methods, path, dependant in routes:
        rules = _rules(dependant)
        assert len(rules) == 1, f"{sorted(methods)} {path} has {len(rules)} access markers"
    # Existing routes, Phase 9/10, Phase 11 audit/backup routes, G5 customer-notified, U2 dashboard/today, U3 reports/summary Portal P3 working-copy/prepared-pdf, R2 price-from-choices, S1 shop details, S4 getting-started, M3 move-off, C2 order delete and P7 edit in Word.
    assert len(routes) == 160  # A1: admin money check (6)


def test_marker_check_detects_unmarked_and_double_marked_routes(settings: Settings) -> None:
    """Negative control: the coverage test above can actually fail."""
    from fastapi import APIRouter

    from backend.app.auth.dependencies import public

    app = create_app(settings, token=TEST_TOKEN, port=TEST_PORT)
    extra = APIRouter(prefix="/api/v1/extra")

    @extra.get("/forgotten")
    def forgotten() -> None:
        return None

    @extra.get("/confused", dependencies=[public()])
    def confused(auth: AuthContext = authenticated()) -> None:
        return None

    app.include_router(extra)
    counts = {path: len(_rules(dependant)) for _methods, path, dependant in _effective_routes(app)}
    assert counts["/api/v1/extra/forgotten"] == 0
    assert counts["/api/v1/extra/confused"] == 2


def test_route_access_table(settings: Settings) -> None:
    """The reviewed list of routes and who may call them (update deliberately)."""
    app = create_app(settings, token=TEST_TOKEN, port=TEST_PORT)
    table = {}
    for methods, path, dependant in _effective_routes(app):
        (rule,) = _rules(dependant)
        for method in methods:
            table[(method, path)] = rule
    public = AccessRule("public")
    signed_in_any = AccessRule("authenticated", allow_password_change_pending=True)
    signed_in_only = AccessRule("authenticated")
    manage = AccessRule("permission", permission=Permission.EMPLOYEES_MANAGE)
    customers_view = AccessRule("permission", permission=Permission.CUSTOMERS_VIEW)
    customers_manage = AccessRule("permission", permission=Permission.CUSTOMERS_MANAGE)
    orders_view = AccessRule("permission", permission=Permission.ORDERS_VIEW)
    orders_view_all = AccessRule("permission", permission=Permission.ORDERS_VIEW_ALL)
    orders_manage = AccessRule("permission", permission=Permission.ORDERS_MANAGE)
    orders_status = AccessRule("permission", permission=Permission.ORDERS_UPDATE_STATUS)
    orders_cancel = AccessRule("permission", permission=Permission.ORDERS_CANCEL)
    orders_adjust = AccessRule("permission", permission=Permission.ORDERS_ADJUST)
    settings_manage = AccessRule("permission", permission=Permission.SETTINGS_MANAGE)
    pricing_view = AccessRule("permission", permission=Permission.PRICING_VIEW)
    pricing_manage = AccessRule("permission", permission=Permission.PRICING_MANAGE)
    documents_view = AccessRule("permission", permission=Permission.DOCUMENTS_VIEW)
    documents_manage = AccessRule("permission", permission=Permission.DOCUMENTS_MANAGE)
    documents_attach = AccessRule("permission", permission=Permission.DOCUMENTS_ATTACH)
    portal_review = AccessRule("permission", permission=Permission.PORTAL_REVIEW)
    portal_manage = AccessRule("permission", permission=Permission.PORTAL_MANAGE)
    portal_qr = AccessRule("permission", permission=Permission.PORTAL_QR)
    printing_run = AccessRule("permission", permission=Permission.PRINTING_RUN)
    payments_record = AccessRule("permission", permission=Permission.PAYMENTS_RECORD)
    receipts_issue = AccessRule("permission", permission=Permission.RECEIPTS_ISSUE)
    reports_view = AccessRule("permission", permission=Permission.REPORTS_VIEW)
    audit_view = AccessRule("permission", permission=Permission.AUDIT_VIEW)
    backups_manage = AccessRule("permission", permission=Permission.BACKUPS_MANAGE)
    print_watch_view = AccessRule("permission", permission=Permission.PRINT_WATCH_VIEW)
    print_watch_explain = AccessRule("permission", permission=Permission.PRINT_WATCH_EXPLAIN)
    money_hand_over = AccessRule("permission", permission=Permission.MONEY_HAND_OVER)
    money_check = AccessRule("permission", permission=Permission.MONEY_CHECK)
    assert table == {
        ("GET", "/health"): public,
        ("GET", "/api/v1/health"): public,
        ("GET", "/api/v1/auth/setup-status"): public,
        ("POST", "/api/v1/auth/setup"): public,
        ("POST", "/api/v1/auth/login"): public,
        ("POST", "/api/v1/auth/logout"): signed_in_any,
        ("GET", "/api/v1/auth/me"): signed_in_any,
        ("GET", "/api/v1/auth/me/picture"): signed_in_any,  # I2: your own picture
        ("POST", "/api/v1/auth/session/heartbeat"): signed_in_any,
        ("POST", "/api/v1/auth/password"): signed_in_any,
        ("POST", "/api/v1/auth/recover"): public,
        ("GET", "/api/v1/employees"): manage,
        ("POST", "/api/v1/employees"): manage,
        ("PATCH", "/api/v1/employees/{employee_id}"): manage,
        ("POST", "/api/v1/employees/{employee_id}/reset-password"): manage,
        ("POST", "/api/v1/employees/{employee_id}/deactivate"): manage,
        ("POST", "/api/v1/employees/{employee_id}/reactivate"): manage,
        ("POST", "/api/v1/employees/{employee_id}/unlock"): manage,
        # I2: only the Owner/Admin sets, shows and removes pictures.
        ("PUT", "/api/v1/employees/{employee_id}/picture"): manage,
        ("GET", "/api/v1/employees/{employee_id}/picture"): manage,
        ("DELETE", "/api/v1/employees/{employee_id}/picture"): manage,
        ("GET", "/api/v1/customers"): customers_view,
        ("POST", "/api/v1/customers"): customers_manage,
        ("GET", "/api/v1/customers/{customer_id}"): customers_view,
        ("PATCH", "/api/v1/customers/{customer_id}"): customers_manage,
        ("POST", "/api/v1/customers/{customer_id}/archive"): customers_manage,
        ("POST", "/api/v1/customers/{customer_id}/unarchive"): customers_manage,
        ("GET", "/api/v1/customers/{customer_id}/orders"): orders_view_all,
        ("GET", "/api/v1/orders"): orders_view,
        ("GET", "/api/v1/dashboard/today"): orders_view,
        ("POST", "/api/v1/orders"): orders_manage,
        ("GET", "/api/v1/orders/{order_id}"): orders_view,
        ("PATCH", "/api/v1/orders/{order_id}"): orders_manage,
        ("POST", "/api/v1/orders/{order_id}/lines"): orders_manage,
        ("PATCH", "/api/v1/orders/{order_id}/lines/{line_id}"): orders_manage,
        ("POST", "/api/v1/orders/{order_id}/lines/{line_id}/remove"): orders_manage,
        ("POST", "/api/v1/orders/{order_id}/lines/{line_id}/price-from-files"): orders_manage,  # T3
        ("POST", "/api/v1/orders/{order_id}/status"): orders_status,
        ("POST", "/api/v1/orders/{order_id}/accept"): orders_status,
        ("POST", "/api/v1/orders/{order_id}/customer-notified"): orders_status,
        ("POST", "/api/v1/orders/{order_id}/cancel"): orders_cancel,
        ("POST", "/api/v1/orders/{order_id}/delete"): orders_cancel,
        ("POST", "/api/v1/orders/{order_id}/reject"): portal_review,
        ("GET", "/api/v1/orders/{order_id}/history"): orders_view,
        ("POST", "/api/v1/orders/{order_id}/adjustments"): orders_adjust,
        ("POST", "/api/v1/orders/{order_id}/adjustments/{adjustment_id}/void"): orders_adjust,
        ("GET", "/api/v1/orders/{order_id}/price-summary"): pricing_view,
        # Phase 9: staff-recorded payments and receipts.
        ("GET", "/api/v1/payments/orders"): payments_record,
        ("GET", "/api/v1/payments/orders/{order_id}"): payments_record,
        ("POST", "/api/v1/payments/orders/{order_id}"): payments_record,
        ("POST", "/api/v1/payments/{payment_id}/receipt"): receipts_issue,
        # T4: cash shifts (closing someone else's needs reports.view too, checked in the service).
        ("GET", "/api/v1/cash-shifts/current"): payments_record,
        ("POST", "/api/v1/cash-shifts"): payments_record,
        ("POST", "/api/v1/cash-shifts/{shift_id}/close"): payments_record,
        ("GET", "/api/v1/cash-shifts"): reports_view,
        ("GET", "/api/v1/money/mine"): money_hand_over,
        ("POST", "/api/v1/money/handovers"): money_hand_over,
        ("GET", "/api/v1/money/overview"): money_check,
        ("GET", "/api/v1/money/days/{day}"): money_check,
        ("GET", "/api/v1/money/handovers/{handover_id}"): money_check,
        ("POST", "/api/v1/money/handovers/{handover_id}/check"): money_check,
        ("GET", "/api/v1/printer-counters/latest"): printing_run,
        ("POST", "/api/v1/printer-counters"): printing_run,
        ("GET", "/api/v1/printer-counters"): reports_view,
        # Phase 10: private cost lists and Owner/Admin reports.
        ("GET", "/api/v1/cost-lists"): pricing_manage,
        ("GET", "/api/v1/cost-lists/current"): pricing_manage,
        ("POST", "/api/v1/cost-lists/draft"): pricing_manage,
        ("GET", "/api/v1/cost-lists/draft"): pricing_manage,
        ("PUT", "/api/v1/cost-lists/draft/services/{service_id}"): pricing_manage,
        ("DELETE", "/api/v1/cost-lists/draft"): pricing_manage,
        ("POST", "/api/v1/cost-lists/draft/publish"): pricing_manage,
        ("GET", "/api/v1/cost-lists/{version_id}"): pricing_manage,
        ("GET", "/api/v1/reports/orders"): reports_view,
        ("GET", "/api/v1/reports/cash"): reports_view,
        ("GET", "/api/v1/reports/staff"): reports_view,  # T4
        ("GET", "/api/v1/reports/summary"): reports_view,
        # Phase 11: Owner/Admin-only audit and backup operations.
        ("GET", "/api/v1/audit"): audit_view,
        ("GET", "/api/v1/backups"): backups_manage,
        ("POST", "/api/v1/backups"): backups_manage,
        ("POST", "/api/v1/backups/restore"): backups_manage,
        ("GET", "/api/v1/settings/order-number-code"): orders_manage,
        ("PUT", "/api/v1/settings/order-number-code"): settings_manage,
        ("GET", "/api/v1/settings/pricing"): pricing_view,
        ("PUT", "/api/v1/settings/pricing"): pricing_manage,
        # S1: the shop's own details
        ("GET", "/api/v1/settings/shop-name"): public,
        ("GET", "/api/v1/settings/shop"): signed_in_only,
        ("PUT", "/api/v1/settings/shop"): settings_manage,
        ("GET", "/api/v1/settings/getting-started"): settings_manage,
        ("PUT", "/api/v1/settings/getting-started"): settings_manage,
        ("GET", "/api/v1/settings/move-off/destinations"): settings_manage,
        ("POST", "/api/v1/settings/move-off"): settings_manage,
        ("GET", "/api/v1/pricing/services"): pricing_view,
        ("POST", "/api/v1/pricing/services"): pricing_manage,
        ("GET", "/api/v1/pricing/services/{service_id}"): pricing_view,
        ("PATCH", "/api/v1/pricing/services/{service_id}"): pricing_manage,
        ("POST", "/api/v1/pricing/services/{service_id}/archive"): pricing_manage,
        ("POST", "/api/v1/pricing/services/{service_id}/unarchive"): pricing_manage,
        ("POST", "/api/v1/pricing/services/{service_id}/options"): pricing_manage,
        ("PATCH", "/api/v1/pricing/options/{option_id}"): pricing_manage,
        ("POST", "/api/v1/pricing/options/{option_id}/choices"): pricing_manage,
        ("PATCH", "/api/v1/pricing/choices/{choice_id}"): pricing_manage,
        ("POST", "/api/v1/pricing/services/{service_id}/addons"): pricing_manage,
        ("PATCH", "/api/v1/pricing/addons/{addon_id}"): pricing_manage,
        ("GET", "/api/v1/pricing/price-lists"): pricing_manage,
        ("GET", "/api/v1/pricing/price-lists/current"): pricing_view,
        ("POST", "/api/v1/pricing/price-lists/draft"): pricing_manage,
        ("GET", "/api/v1/pricing/price-lists/draft"): pricing_manage,
        ("PATCH", "/api/v1/pricing/price-lists/draft"): pricing_manage,
        ("DELETE", "/api/v1/pricing/price-lists/draft"): pricing_manage,
        ("PUT", "/api/v1/pricing/price-lists/draft/services/{service_id}"): pricing_manage,
        ("PUT", "/api/v1/pricing/price-lists/draft/taxes"): pricing_manage,
        ("POST", "/api/v1/pricing/price-lists/draft/publish"): pricing_manage,
        ("POST", "/api/v1/pricing/price-lists/draft/calculate"): pricing_manage,
        ("GET", "/api/v1/pricing/price-lists/{version_id}"): pricing_manage,
        ("POST", "/api/v1/pricing/calculate"): pricing_view,
        ("POST", "/api/v1/pricing/starter-catalogue"): pricing_manage,
        # Phase 7 M1: documents
        ("GET", "/api/v1/documents"): documents_view,
        ("POST", "/api/v1/documents"): documents_attach,  # T3: cashiers attach pen-drive files
        ("GET", "/api/v1/documents/{document_id}"): documents_view,
        ("GET", "/api/v1/documents/{document_id}/file"): documents_view,
        ("POST", "/api/v1/documents/{document_id}/verify"): documents_view,
        ("POST", "/api/v1/documents/{document_id}/remove"): documents_manage,
        # Phase 7 M2: preparation
        ("GET", "/api/v1/documents/{document_id}/prepared"): documents_view,
        ("GET", "/api/v1/documents/{document_id}/previews/{page}"): documents_view,
        ("POST", "/api/v1/documents/{document_id}/prepare"): documents_manage,
        ("POST", "/api/v1/documents/{document_id}/line"): documents_manage,
        # Portal P3: Office files prepared by staff
        ("POST", "/api/v1/documents/{document_id}/working-copy"): documents_manage,
        ("POST", "/api/v1/documents/{document_id}/prepared-pdf"): documents_manage,
        # R2: a converted portal file's line priced from the customer's choices
        ("POST", "/api/v1/documents/{document_id}/price-from-choices"): orders_manage,
        ("POST", "/api/v1/documents/{document_id}/use-edited-copy"): documents_manage,
        ("GET", "/api/v1/documents/{document_id}/price-check"): pricing_view,
        ("POST", "/api/v1/documents/{document_id}/update-price"): orders_manage,
        # Phase 8: printing is separate from document management.
        ("GET", "/api/v1/print-jobs"): printing_run,
        ("POST", "/api/v1/print-jobs"): printing_run,
        ("GET", "/api/v1/print-jobs/{attempt_id}/file"): printing_run,
        ("GET", "/api/v1/print-jobs/settings/{document_id}"): printing_run,
        ("POST", "/api/v1/print-jobs/{attempt_id}/submitted"): printing_run,
        ("POST", "/api/v1/print-jobs/{attempt_id}/confirm"): printing_run,
        # Phase 7 M3: customer upload portal (staff side)
        ("GET", "/api/v1/portal/status"): portal_qr,
        ("GET", "/api/v1/portal/qr.svg"): portal_qr,
        ("PUT", "/api/v1/portal/settings"): portal_manage,
        ("PUT", "/api/v1/portal/print-options"): portal_manage,
        ("PUT", "/api/v1/portal/payment-details"): portal_manage,
        ("POST", "/api/v1/portal/settings/new-key"): portal_manage,
        ("PUT", "/api/v1/portal/services/{service_id}"): portal_manage,
        ("GET", "/api/v1/portal/requests"): portal_review,
        ("GET", "/api/v1/portal/requests/{request_id}"): portal_review,
        ("POST", "/api/v1/portal/requests/{request_id}/review"): portal_review,
        ("POST", "/api/v1/portal/requests/{request_id}/accept"): portal_review,
        ("POST", "/api/v1/portal/requests/{request_id}/reject"): portal_review,
        # W2: online ordering (Owner/Admin sets it up; QR holders may show the link)
        ("GET", "/api/v1/online/status"): portal_qr,
        ("GET", "/api/v1/online/qr.svg"): portal_qr,
        ("PUT", "/api/v1/online/settings"): settings_manage,
        ("PUT", "/api/v1/online/token"): settings_manage,
        ("DELETE", "/api/v1/online/token"): settings_manage,
        ("POST", "/api/v1/online/restart"): settings_manage,
        # V4: the print watch (Owner/Admin only: customers' file names)
        ("GET", "/api/v1/print-watch/summary"): print_watch_view,
        ("GET", "/api/v1/print-watch/days/{day}"): print_watch_view,
        ("POST", "/api/v1/print-watch/prints/{print_id}/explanation"): print_watch_explain,
        ("POST", "/api/v1/print-watch/check-now"): print_watch_view,
    }


# --- the role matrix ---------------------------------------------------------------------


def test_role_permissions_match_the_agreed_boundaries() -> None:
    assert ROLE_PERMISSIONS[Role.ADMIN] == frozenset(Permission)
    assert {p.value for p in ROLE_PERMISSIONS[Role.CASHIER]} == {
        "customers.view",
        "customers.manage",
        "orders.view",
        "orders.manage",
        "orders.view_all",
        "orders.update_status",
        "payments.record",
        "receipts.issue",
        "pricing.view",  # Phase 6: see prices and calculate; never change them
        "documents.view",  # Phase 7 M1: see documents
        "documents.attach",  # T3: attach files to desk orders they made (no removing)
        "portal.review",  # Phase 7 M3: review customers' portal requests
        "portal.qr",  # show the portal's QR code
        "printing.run",  # Phase 8: print, without upload or removal permission
        "money.hand_over",  # A1: hand over their money for the admin's check
    }
    # Operators: all OPEN orders (no orders.view_all), move statuses, no editing or cancelling.
    assert {p.value for p in ROLE_PERMISSIONS[Role.OPERATOR]} == {
        "orders.view",
        "orders.update_status",
        "documents.view",
        "documents.attach",
        "documents.manage",
        "print_queue.manage",
        "printing.run",
        "portal.qr",  # show customers the portal's QR code; never their requests
    }
    assert "portal.review" not in {p.value for p in ROLE_PERMISSIONS[Role.OPERATOR]}
    admin_only = {
        "employees.manage",
        "settings.manage",
        "pricing.manage",
        "reports.view",
        "backups.manage",
        "audit.view",
        "orders.adjust_unlimited",
        "portal.manage",
        # T1 (owner's decision, anti-theft): no staff discounts, only the
        # Owner/Admin cancels or deletes orders or corrects printed ones.
        "orders.adjust",
        "orders.cancel",
        "orders.correct_printed",
        # V-series (owner's decision): only the Owner/Admin sees prints made outside PrintFlow.
        "print_watch.view",
        "print_watch.explain",
        # A-series (owner's decision): only the Owner/Admin counts and accepts the money.
        "money.check",
    }
    for role in (Role.CASHIER, Role.OPERATOR):
        assert not admin_only & {p.value for p in ROLE_PERMISSIONS[role]}
    assert "documents.manage" not in {p.value for p in ROLE_PERMISSIONS[Role.CASHIER]}
    assert "print_queue.manage" not in {p.value for p in ROLE_PERMISSIONS[Role.CASHIER]}


def test_every_role_is_mapped_and_matches_the_database_constraint() -> None:
    assert set(ROLE_PERMISSIONS) == set(Role)
    assert set(ROLE_VALUES) == {role.value for role in Role}


def test_unknown_role_has_no_permissions() -> None:
    assert permissions_for("superuser") == frozenset()


# --- enforcement ---------------------------------------------------------------------------


@pytest.fixture
def guarded_app(settings: Settings, database: Database) -> FastAPI:
    """The real app plus test-only routes using each kind of marker."""
    app = create_app(settings, token=TEST_TOKEN, port=TEST_PORT, database=database)

    @app.get("/api/v1/_test/employees-only")
    def employees_only(auth: AuthContext = require(Permission.EMPLOYEES_MANAGE)) -> dict[str, str]:
        return {"who": auth.username}

    @app.get("/api/v1/_test/printing")
    def printing(auth: AuthContext = require(Permission.PRINTING_RUN)) -> dict[str, str]:
        return {"who": auth.username}

    @app.get("/api/v1/_test/payments")
    def payments(auth: AuthContext = require(Permission.PAYMENTS_RECORD)) -> dict[str, str]:
        return {"who": auth.username}

    @app.get("/api/v1/_test/signed-in")
    def signed_in(auth: AuthContext = authenticated()) -> dict[str, str]:
        return {"who": auth.username}

    return app


@pytest.fixture
def guarded(guarded_app: FastAPI, database: Database) -> Iterator[tuple[TestClient, dict[str, str]]]:
    with TestClient(guarded_app, base_url=TEST_BASE_URL, raise_server_exceptions=False) as client:
        setup_owner(client)
        add_employee(database, "ama", role="cashier")
        add_employee(database, "kojo", role="operator")
        add_employee(database, "esi", role="cashier", must_change_password=True)
        tokens = {
            "admin": login_token(client, OWNER_USERNAME, OWNER_PASSWORD),
            "cashier": login_token(client, "ama", STAFF_PASSWORD),
            "operator": login_token(client, "kojo", STAFF_PASSWORD),
            "must_change": login_token(client, "esi", STAFF_PASSWORD),
        }
        yield client, tokens


@pytest.mark.parametrize(
    ("path", "allowed"),
    [
        ("/api/v1/_test/employees-only", {"admin"}),
        ("/api/v1/_test/printing", {"admin", "cashier", "operator"}),
        ("/api/v1/_test/payments", {"admin", "cashier"}),
        ("/api/v1/_test/signed-in", {"admin", "cashier", "operator"}),
    ],
)
def test_backend_enforces_permissions(guarded: tuple[TestClient, dict[str, str]], path: str, allowed: set[str]) -> None:
    client, tokens = guarded
    for role in ("admin", "cashier", "operator"):
        response = client.get(path, headers=session_headers(tokens[role]))
        expected = 200 if role in allowed else 403
        assert response.status_code == expected, (role, path, response.text)
        if expected == 403:
            assert response.json()["error"]["code"] == "forbidden"


def test_permission_denials_are_audited(guarded: tuple[TestClient, dict[str, str]], database: Database) -> None:
    client, tokens = guarded
    client.get("/api/v1/_test/employees-only", headers=session_headers(tokens["cashier"]))
    rows = audit_rows(database, "auth.permission_denied")
    assert len(rows) == 1
    assert rows[0].outcome == "denied"
    assert details_of(rows[0]) == {"permission": "employees.manage", "route": "/api/v1/_test/employees-only"}


def test_no_session_means_401_on_protected_routes(guarded: tuple[TestClient, dict[str, str]]) -> None:
    client, _tokens = guarded
    for path in ("/api/v1/_test/employees-only", "/api/v1/_test/signed-in", "/api/v1/auth/me"):
        response = client.get(path, headers=AUTH_HEADERS)
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "session_invalid"


def test_pending_password_change_blocks_everything_else(guarded: tuple[TestClient, dict[str, str]]) -> None:
    client, tokens = guarded
    headers = session_headers(tokens["must_change"])
    for path in ("/api/v1/_test/payments", "/api/v1/_test/signed-in"):
        response = client.get(path, headers=headers)
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "password_change_required"

    me = client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["employee"]["must_change_password"] is True
    assert client.post("/api/v1/auth/session/heartbeat", headers=headers).status_code == 200
    assert client.post("/api/v1/auth/logout", headers=headers).status_code == 204

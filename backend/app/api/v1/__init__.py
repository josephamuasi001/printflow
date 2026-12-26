"""Version 1 of the PrintFlow local API (mounted at /api/v1)."""

from fastapi import APIRouter

from backend.app.api.v1 import audit, auth, backups, cash_shifts, costs, customers, dashboard, documents, employees, health, money, online, orders, payments, portal, pricing, print_jobs, print_watch, printer_counters, settings, staff_report

router = APIRouter(prefix="/api/v1")
router.include_router(health.router)
router.include_router(audit.router)
router.include_router(backups.router)
router.include_router(auth.router)
router.include_router(employees.router)
router.include_router(customers.router)
router.include_router(orders.router)
router.include_router(pricing.router)
router.include_router(documents.router)
router.include_router(print_jobs.router)
router.include_router(payments.router)
router.include_router(cash_shifts.router)
router.include_router(money.router)
router.include_router(printer_counters.router)
router.include_router(print_watch.router)
router.include_router(costs.router)
router.include_router(staff_report.router)
router.include_router(settings.router)
router.include_router(portal.router)
router.include_router(online.router)
router.include_router(dashboard.router)

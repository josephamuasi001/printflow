"""Turn service-layer exceptions into the standard JSON errors.

One place, so every route reports the same situation with the same status
and code, and the frontend can rely on the codes.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from backend.app.auth.passwords import HashingBusyError
from backend.app.core.errors import ApiError
from backend.app.services import adjustments as adjustment_service
from backend.app.services import auth as auth_service
from backend.app.services import customers as customer_service
from backend.app.services import employees as employee_service
from backend.app.services import order_numbers
from backend.app.services import page_sets
from backend.app.services import employee_photos
from backend.app.services import orders as order_service
from backend.app.services.documents import detect as document_detect
from backend.app.services.documents import records as document_records
from backend.app.services.documents import storage as document_storage
from backend.app.services import print_settings as print_settings_service
from backend.app.services import printing as printing_service
from backend.app.services import cash_shifts as cash_shift_service
from backend.app.services import money_check as money_check_service
from backend.app.services import payments as payment_service
from backend.app.services import printer_counters as printer_counter_service
from backend.app.services.print_watch import review as print_watch_review
from backend.app.services import reports as report_service
from backend.app.services import shop as shop_service
from backend.app.services import shop_transfer
from backend.app.services.money import MoneyInputError
from backend.app.services.portal import PortalError
from backend.app.services.pricing import common as pricing_common
from backend.app.services.pricing import engine as pricing_engine

_PRICING_NOT_FOUND = {
    "service": "Service not found.",
    "option": "Option not found.",
    "choice": "Choice not found.",
    "addon": "Extra not found.",
    "price_list": "Price list not found.",
    "draft": "There is no draft price list. Start one first.",
    "current": "No price list has been published yet.",
    "cost_list": "Cost list not found.",
    "cost_draft": "There is no draft cost list. Start one first.",
    "cost_current": "No cost list has been published yet.",
}


@contextmanager
def translate_service_errors() -> Iterator[None]:
    try:
        yield
    except HashingBusyError:
        raise ApiError(
            503,
            "PrintFlow is busy checking passwords. Please try again in a moment.",
            code="busy",
            headers={"Retry-After": "5"},
        ) from None
    # --- sign-in, setup, own password, recovery ---
    except auth_service.InvalidCredentialsError:
        raise ApiError(401, "Incorrect username or password.", code="invalid_credentials") from None
    except auth_service.SetupAlreadyDoneError:
        raise ApiError(409, "PrintFlow has already been set up.", code="setup_already_done") from None
    except auth_service.CurrentPasswordIncorrectError:
        raise ApiError(403, "Your current password is incorrect.", code="current_password_incorrect") from None
    except auth_service.AccountLockedError:
        raise ApiError(
            403,
            "Too many incorrect attempts. Try again later or ask an Owner/Admin to unlock your account.",
            code="account_locked",
        ) from None
    except auth_service.RecoveryFailedError:
        raise ApiError(401, "The username or recovery code is incorrect.", code="recovery_failed") from None
    except auth_service.InvalidUsernameError as error:
        raise ApiError(422, str(error), code="invalid_username") from None
    except auth_service.InvalidFullNameError as error:
        raise ApiError(422, str(error), code="invalid_full_name") from None
    except auth_service.PasswordRejectedError as error:
        details = [{"code": p.code, "message": p.message} for p in error.problems]
        raise ApiError(422, "Choose a stronger password.", code="weak_password", details=details) from None
    # --- employee management ---
    except employee_service.EmployeeNotFoundError:
        raise ApiError(404, "Employee not found.", code="not_found") from None
    except employee_service.UsernameTakenError:
        raise ApiError(409, "That username is already used by another employee.", code="username_taken") from None
    except employee_service.LastAdminError:
        raise ApiError(
            409, "PrintFlow must keep at least one active Owner/Admin.", code="last_admin"
        ) from None
    except employee_service.SelfActionError as error:
        raise ApiError(409, error.message, code=error.code) from None
    except employee_service.InvalidRoleError as error:
        raise ApiError(422, str(error), code="invalid_role") from None
    except employee_service.NotPermittedError:
        raise ApiError(403, "You do not have permission to do this.", code="forbidden") from None
    except employee_photos.PhotoError as error:
        raise ApiError(error.status, error.message, code=error.code) from None
    # --- customers ---
    except customer_service.CustomerNotFoundError:
        raise ApiError(404, "Customer not found.", code="not_found") from None
    except shop_transfer.ShopTransferError as error:
        raise ApiError(error.status, error.message, code=error.code) from None
    except shop_service.ShopInputError as error:
        raise ApiError(422, error.message, code=error.code) from None
    except customer_service.InvalidPhoneError as error:
        raise ApiError(422, str(error), code="invalid_phone") from None
    except customer_service.CustomerArchivedError:
        raise ApiError(
            409, "This customer is archived. Restore the customer before editing.", code="customer_archived"
        ) from None
    except customer_service.NotPermittedError:
        raise ApiError(403, "You do not have permission to do this.", code="forbidden") from None
    # --- orders ---
    except order_service.OrderNotFoundError:
        raise ApiError(404, "Order not found.", code="not_found") from None
    except order_service.LineNotFoundError:
        raise ApiError(404, "Order line not found.", code="not_found") from None
    except order_service.OrderChangedError:
        raise ApiError(
            409, "This order was changed by someone else. Reload it and try again.", code="order_changed"
        ) from None
    except order_service.OrderClosedError:
        raise ApiError(
            409, "This order is collected or cancelled and can no longer be changed.", code="order_closed"
        ) from None
    except order_service.InvalidTransitionError as error:
        raise ApiError(409, error.message, code="invalid_transition") from None
    except order_service.OrderInputError as error:
        raise ApiError(error.status, error.message, code=error.code) from None
    except order_service.NotPermittedError:
        raise ApiError(403, "You do not have permission to do this.", code="forbidden") from None
    # --- discounts and surcharges ---
    except adjustment_service.AdjustmentNotFoundError:
        raise ApiError(404, "Adjustment not found.", code="not_found") from None
    except adjustment_service.OrderNotPricedError:
        raise ApiError(
            409, "Price every line of this order before adding a discount or surcharge.", code="order_not_priced"
        ) from None
    except adjustment_service.OwnerAdminRequiredError as error:
        raise ApiError(403, error.message, code="owner_admin_required") from None
    except order_service.OrderHasPaymentsError:
        raise ApiError(409, "This order has a payment, so it cannot be deleted.", code="order_has_payments") from None
    except order_numbers.InvalidOrderNumberCodeError as error:
        raise ApiError(422, str(error), code="invalid_order_number_code") from None
    except order_numbers.OrderNumberCodeLockedError:
        raise ApiError(
            409,
            "This year already has orders, so the shop code can only change at the start of next year.",
            code="order_number_code_locked",
        ) from None
    except order_numbers.OrderNumbersExhaustedError:
        raise ApiError(
            409, "All 999,999 order numbers for this year are used.", code="order_numbers_exhausted"
        ) from None
    # --- pricing ---
    except pricing_common.NotPermittedError:
        raise ApiError(403, "You do not have permission to do this.", code="forbidden") from None
    except pricing_common.NotFoundError as error:
        code = (
            "no_published_price_list" if error.what == "current" else
            "no_published_cost_list" if error.what == "cost_current" else
            "no_draft_cost_list" if error.what == "cost_draft" else
            "not_found"
        )
        raise ApiError(404, _PRICING_NOT_FOUND.get(error.what, "Not found."), code=code) from None
    except pricing_common.PricingRuleError as error:
        raise ApiError(error.status, error.message, code=error.code) from None
    except pricing_common.PriceProblemsError as error:
        details = [{"code": p.code, "message": p.message} for p in error.problems]
        raise ApiError(422, error.message, code=error.code, details=details) from None
    except pricing_engine.PricingInputError as error:
        raise ApiError(422, error.message, code=error.code) from None
    except page_sets.PageSetError as error:
        raise ApiError(422, error.message, code=error.code) from None
    except pricing_engine.NotOfferedError as error:
        raise ApiError(422, error.message, code="not_offered") from None
    except MoneyInputError as error:
        raise ApiError(422, str(error), code="invalid_amount") from None
    # --- customer upload portal (Phase 7 M3) ---
    except PortalError as error:
        raise ApiError(error.status, error.message, code=error.code) from None
    # --- documents ---
    except document_records.DocumentNotFoundError:
        raise ApiError(404, "Document not found.", code="not_found") from None
    except document_records.DocumentRemovedError:
        raise ApiError(409, "This document has been removed.", code="document_removed") from None
    except document_records.FileRefusedError as error:
        raise ApiError(422, error.message, code=error.code) from None
    except document_records.DocumentInputError as error:
        raise ApiError(error.status, error.message, code=error.code) from None
    except document_records.FileIntegrityError:
        raise ApiError(
            409,
            "The stored file is missing or has changed since it was uploaded, so it cannot be used. "
            "Upload the file again.",
            code="file_integrity_failed",
        ) from None
    except document_records.NotPreparedError:
        raise ApiError(409, "This document has no prepared file or preview yet.", code="not_prepared") from None
    except document_detect.FileNameError as error:
        raise ApiError(422, error.message, code=error.code) from None
    except document_storage.DiskFullError:
        raise ApiError(
            507, "There is not enough free disk space for this file. Free some space and try again.", code="disk_full"
        ) from None
    # --- staff printing ---
    except printing_service.PrintJobError as error:
        raise ApiError(error.status, error.message, code=error.code) from None
    except print_settings_service.PrintSettingsError as error:
        raise ApiError(error.status, error.message, code=error.code) from None
    # --- payments and receipts ---
    except payment_service.PaymentError as error:
        raise ApiError(error.status, error.message, code=error.code) from None
    except cash_shift_service.ShiftError as error:
        raise ApiError(error.status, error.message, code=error.code) from None
    except money_check_service.MoneyCheckError as error:
        raise ApiError(error.status, error.message, code=error.code) from None
    except printer_counter_service.CounterError as error:
        raise ApiError(error.status, error.message, code=error.code) from None
    except print_watch_review.PrintWatchError as error:
        raise ApiError(error.status, error.message, code=error.code) from None
    except report_service.ReportInputError as error:
        raise ApiError(422, error.message, code="invalid_date_range") from None

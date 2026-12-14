"""Turn service-layer exceptions into the standard JSON errors.

One place, so every route reports the same situation with the same status
and code, and the frontend can rely on the codes.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from backend.app.auth.passwords import HashingBusyError
from backend.app.core.errors import ApiError
from backend.app.services import auth as auth_service
from backend.app.services import customers as customer_service
from backend.app.services import employees as employee_service
from backend.app.services import order_numbers
from backend.app.services import orders as order_service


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
    # --- customers ---
    except customer_service.CustomerNotFoundError:
        raise ApiError(404, "Customer not found.", code="not_found") from None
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

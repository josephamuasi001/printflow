"""Staff-initiated Windows printing and print-attempt history (Phase 8).

Phase 12 M5: ``GET /print-jobs/settings/{document_id}`` gives the settings the
file's order line asks for; ``POST /print-jobs`` needs staff's confirmation
of them and saves it on the attempt. No prices are ever returned here.

T2: the settings say which jobs of the file were already sent to a printer;
printing one again is a reprint and needs ``reprint_reason``. Each attempt
shows whether it was the order's print or a (free) reprint.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Request, Response
from fastapi import Path as Path_
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from backend.app.api.v1.documents import (
    DocumentOut,
    EmployeeRef,
    RequestedSettingsOut,
    _database,
    _documents_dir,
    _no_store,
    _out,
    requested_out,
)
from backend.app.api.v1.service_errors import translate_service_errors
from backend.app.auth.dependencies import require
from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.models.order import STATUS_LABELS as ORDER_STATUS_LABELS
from backend.app.models.print_attempt import PrintAttempt
from backend.app.services import print_settings, printing

router = APIRouter(prefix="/print-jobs", tags=["printing"])


class ConfirmedSettingsOut(BaseModel):
    source: str | None
    line_no: int | None
    paper: str
    colour: str
    sides: str
    copies: int
    extras: list[str]
    chosen_by_staff: list[str]
    # K4: which job of a file with some pages in colour, and its pages.
    part: str | None = None
    pages: str | None = None
    grey_pages: str | None = None
    # O3: "portrait" / "landscape" sent to the printer; null = Automatic.
    orientation: str | None = None


class PrintAttemptOut(BaseModel):
    id: uuid.UUID
    document_id: uuid.UUID
    order_id: uuid.UUID
    employee: EmployeeRef
    outcome: str
    printer_name: str | None
    submitted_at: datetime | None
    confirmed_at: datetime | None
    reason: str | None
    created_at: datetime
    # What staff confirmed before printing (Phase 12 M5); empty for older attempts.
    settings: ConfirmedSettingsOut | None
    settings_confirmed_at: datetime | None
    # T2 (null on attempts made before 0.7.0): "order" or "reprint" once sent
    # to the printer, why it was printed again, pages per copy and copies.
    print_kind: Literal["order", "reprint"] | None = None
    reprint_reason: str | None = None
    pages: int | None = None
    copies: int | None = None


class PrintRequestOut(RequestedSettingsOut):
    # T2: jobs already sent to a printer: "file", or "colour" / "black_white"
    # for a file with some pages in colour. Printing one again is a reprint.
    already_sent: list[str] = []


class QueueItemOut(BaseModel):
    document: DocumentOut
    order_number: str
    order_status: str
    order_status_label: str
    attempts: list[PrintAttemptOut]


class QueueOut(BaseModel):
    documents: list[QueueItemOut]


class ConfirmedSettingsBody(BaseModel):
    """Every printer setting, as staff checked it on the printer."""

    model_config = ConfigDict(extra="forbid")

    paper: Annotated[str, Field(min_length=1, max_length=print_settings.PAPER_MAX_LENGTH)]
    colour: Literal["black_white", "colour"]
    sides: Literal["single", "double"]
    copies: Annotated[StrictInt, Field(ge=1, le=10_000)]
    chosen_by_staff: Annotated[list[Literal["paper", "colour", "sides", "copies"]], Field(max_length=4)] = []
    # K4: required for a file with some pages in colour (each job is printed separately).
    part: Literal["colour", "black_white"] | None = None


class CreateAttemptBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_id: uuid.UUID
    confirmed: ConfirmedSettingsBody
    # T2: required when this file (or this part of it) was already printed.
    reprint_reason: Annotated[str | None, Field(max_length=printing.REPRINT_REASON_MAX)] = None


class SubmissionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    printer_name: Annotated[str | None, Field(max_length=200)] = None
    manually_confirmed: bool = False


class ConfirmBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    outcome: Literal["printed", "cancelled", "failed"]
    reason: Annotated[str | None, Field(max_length=500)] = None


def _attempt_out(attempt: PrintAttempt, full_name: str | None = None) -> PrintAttemptOut:
    return PrintAttemptOut(
        id=attempt.id,
        document_id=attempt.document_id,
        order_id=attempt.order_id,
        employee=EmployeeRef(id=attempt.employee_id, full_name=full_name),
        outcome=attempt.outcome,
        printer_name=attempt.printer_name,
        submitted_at=attempt.submitted_at,
        confirmed_at=attempt.confirmed_at,
        reason=attempt.reason,
        created_at=attempt.created_at,
        settings=_settings_out(attempt),
        settings_confirmed_at=attempt.settings_confirmed_at,
        print_kind=attempt.print_kind,  # type: ignore[arg-type]
        reprint_reason=attempt.reprint_reason,
        pages=attempt.pages,
        copies=attempt.copies,
    )


def _settings_out(attempt: PrintAttempt) -> ConfirmedSettingsOut | None:
    saved = print_settings.from_json(attempt.requested_settings)
    if saved is None:
        return None
    return ConfirmedSettingsOut(
        source=saved.get("source"),
        line_no=saved.get("line_no"),
        paper=saved["paper"],
        colour=saved["colour"],
        sides=saved["sides"],
        copies=saved["copies"],
        extras=list(saved.get("extras", [])),
        chosen_by_staff=list(saved.get("chosen_by_staff", [])),
        part=saved.get("part"),
        pages=saved.get("pages"),
        grey_pages=saved.get("grey_pages"),
        orientation=saved.get("orientation"),
    )


@router.get("", response_model=QueueOut)
def get_print_queue(
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.PRINTING_RUN),
) -> QueueOut:
    _no_store(response)
    with translate_service_errors():
        items = printing.list_queue(_database(request), auth)
    return QueueOut(
        documents=[
            QueueItemOut(
                document=_out(item.document),
                order_number=item.order_number,
                order_status=item.order_status,
                order_status_label=ORDER_STATUS_LABELS[item.order_status],
                attempts=[_attempt_out(attempt, full_name) for attempt, full_name in item.attempts],
            )
            for item in items
        ]
    )


@router.post("", response_model=PrintAttemptOut, status_code=201)
def create_print_attempt(
    body: CreateAttemptBody,
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.PRINTING_RUN),
) -> PrintAttemptOut:
    _no_store(response)
    with translate_service_errors():
        attempt = printing.create_attempt(
            _database(request),
            auth,
            _documents_dir(request),
            body.document_id,
            print_settings.Confirmed(
                paper=body.confirmed.paper,
                colour=body.confirmed.colour,
                sides=body.confirmed.sides,
                copies=body.confirmed.copies,
                chosen_by_staff=list(body.confirmed.chosen_by_staff),
                part=body.confirmed.part,
            ),
            reprint_reason=body.reprint_reason,
        )
    return _attempt_out(attempt)


@router.get("/settings/{document_id}", response_model=PrintRequestOut)
def get_print_settings(
    document_id: Annotated[uuid.UUID, Path_()],
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.PRINTING_RUN),
) -> PrintRequestOut:
    _no_store(response)
    with translate_service_errors():
        found = printing.requested_settings(_database(request), auth, document_id)
    out = requested_out(found.requested)
    assert out is not None
    return PrintRequestOut(**out.model_dump(), already_sent=sorted(found.already_sent))


@router.get("/{attempt_id}/file")
def get_print_file(
    attempt_id: Annotated[uuid.UUID, Path_()],
    request: Request,
    auth: AuthContext = require(Permission.PRINTING_RUN),
) -> Response:
    with translate_service_errors():
        data = printing.prepared_file_for_attempt(
            _database(request), auth, _documents_dir(request), attempt_id
        )
    return Response(
        content=data,
        media_type="application/pdf",
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": 'inline; filename="printflow-prepared.pdf"',
        },
    )


@router.post("/{attempt_id}/submitted", response_model=PrintAttemptOut)
def record_submission(
    attempt_id: Annotated[uuid.UUID, Path_()],
    body: SubmissionBody,
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.PRINTING_RUN),
) -> PrintAttemptOut:
    _no_store(response)
    with translate_service_errors():
        attempt = printing.report_submission(
            _database(request),
            auth,
            attempt_id,
            printer_name=body.printer_name,
            manually_confirmed=body.manually_confirmed,
        )
    return _attempt_out(attempt)


@router.post("/{attempt_id}/confirm", response_model=PrintAttemptOut)
def confirm_outcome(
    attempt_id: Annotated[uuid.UUID, Path_()],
    body: ConfirmBody,
    request: Request,
    response: Response,
    auth: AuthContext = require(Permission.PRINTING_RUN),
) -> PrintAttemptOut:
    _no_store(response)
    with translate_service_errors():
        attempt = printing.confirm_outcome(
            _database(request),
            auth,
            attempt_id,
            outcome=body.outcome,
            reason=body.reason,
        )
    return _attempt_out(attempt)

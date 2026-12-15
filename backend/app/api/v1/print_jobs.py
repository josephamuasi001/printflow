"""Staff-initiated Windows printing and print-attempt history (Phase 8)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Request, Response
from fastapi import Path as Path_
from pydantic import BaseModel, ConfigDict, Field

from backend.app.api.v1.documents import DocumentOut, EmployeeRef, _database, _documents_dir, _no_store, _out
from backend.app.api.v1.service_errors import translate_service_errors
from backend.app.auth.dependencies import require
from backend.app.auth.roles import Permission
from backend.app.auth.sessions import AuthContext
from backend.app.models.order import STATUS_LABELS as ORDER_STATUS_LABELS
from backend.app.models.print_attempt import PrintAttempt
from backend.app.services import printing

router = APIRouter(prefix="/print-jobs", tags=["printing"])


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


class QueueItemOut(BaseModel):
    document: DocumentOut
    order_number: str
    order_status: str
    order_status_label: str
    attempts: list[PrintAttemptOut]


class QueueOut(BaseModel):
    documents: list[QueueItemOut]


class CreateAttemptBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_id: uuid.UUID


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
            _database(request), auth, _documents_dir(request), body.document_id
        )
    return _attempt_out(attempt)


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

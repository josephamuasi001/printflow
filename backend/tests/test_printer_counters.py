"""T4: printer counter readings, compared with the pages PrintFlow sent."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError

from backend.app.core.config import Settings
from backend.app.db.session import Database
from backend.app.models.print_attempt import PrintAttempt
from backend.app.models.printer_counter import PrinterCounterReading
from backend.app.services.documents import preparation
from backend.tests import document_helpers as h
from backend.tests.auth_helpers import audit_rows, details_of
from backend.tests.order_helpers import Staff, error_code, staff  # noqa: F401
from backend.tests.pricing_helpers import ok
from backend.tests.test_documents_api import uploaded
from backend.tests.test_order_progress import print_it
from backend.tests.test_payments import printing, priced_order  # noqa: F401

COUNTERS = "/api/v1/printer-counters"
PRINTER = "Test printer"  # the name print_it sends


def read(client: TestClient, who: Any, reading: Any, note: str | None = None, printer: str = PRINTER):
    body: dict[str, Any] = {"printer_name": printer, "reading": reading}
    if note is not None:
        body["note"] = note
    return client.post(COUNTERS, json=body, headers=who.headers)


def test_counter_rise_is_shown_next_to_the_pages_printflow_sent(
    client: TestClient,
    database: Database,
    settings: Settings,
    staff: Staff,  # noqa: F811
    priced_order: dict[str, Any],  # noqa: F811
) -> None:
    first = ok(read(client, staff.operator, 1000), 201)
    assert (first["previous_reading"], first["counter_went_up"], first["pages_sent"], first["unexplained"]) == (
        None,
        None,
        None,
        None,
    )

    document = uploaded(client, staff.operator, priced_order["id"], "thesis.pdf", h.pdf_bytes(2))
    assert preparation.prepare_next(database, settings.documents_dir) is not None
    print_it(client, staff.operator, document["id"])
    with database.read() as session:
        attempt = session.scalars(select(PrintAttempt)).one()
        sent = (attempt.pages or 0) * (attempt.copies or 1)
    assert sent > 0

    # Another printer's readings do not mix in.
    ok(read(client, staff.operator, 50, printer="Office laser"), 201)

    second = ok(read(client, staff.cashier, 1000 + sent + 7), 201)
    assert (second["previous_reading"], second["counter_went_up"]) == (1000, sent + 7)
    assert (second["pages_sent"], second["unexplained"]) == (sent, 7)
    assert second["taken_by"]["id"] != first["taken_by"]["id"]
    details = details_of(audit_rows(database, "printer_counter.recorded")[-1])
    assert details == {"reading": 1000 + sent + 7, "counter_went_up": sent + 7, "pages_sent": sent, "with_note": False}

    # The owner sees every reading, newest first; staff see only the latest of each printer.
    listed = ok(client.get(COUNTERS, headers=staff.owner.headers))["readings"]
    assert [row["reading"] for row in listed] == [1000 + sent + 7, 50, 1000]
    only = ok(client.get(f"{COUNTERS}?printer={PRINTER}", headers=staff.owner.headers))["readings"]
    assert [row["reading"] for row in only] == [1000 + sent + 7, 1000]
    latest = ok(client.get(f"{COUNTERS}/latest", headers=staff.operator.headers))["readings"]
    assert [(row["printer_name"], row["reading"]) for row in latest] == [("Office laser", 50), (PRINTER, 1000 + sent + 7)]
    for who in (staff.cashier, staff.operator):
        assert error_code(client.get(COUNTERS, headers=who.headers)) == (403, "forbidden")


def test_a_lower_reading_needs_a_note_and_bad_readings_are_refused(
    client: TestClient, staff: Staff  # noqa: F811
) -> None:
    ok(read(client, staff.operator, 500), 201)
    assert error_code(read(client, staff.operator, 400)) == (409, "reading_went_down")
    reset = ok(read(client, staff.operator, 3, note="Counter reset by the technician"), 201)
    assert (reset["counter_went_up"], reset["note"]) == (-497, "Counter reset by the technician")

    for bad in (-1, 10**13, "12", 1.5, True):
        assert read(client, staff.operator, bad).status_code == 422, bad
    assert error_code(read(client, staff.operator, 10, printer="   ")) == (422, "invalid_printer_name")
    assert error_code(read(client, staff.operator, 10, note="x")) == (422, "invalid_note")


def test_readings_are_never_changed_or_deleted(client: TestClient, database: Database, staff: Staff) -> None:  # noqa: F811
    reading_id = uuid.UUID(ok(read(client, staff.operator, 10), 201)["id"])
    for statement in (
        update(PrinterCounterReading).where(PrinterCounterReading.id == reading_id).values(reading=11),
        delete(PrinterCounterReading).where(PrinterCounterReading.id == reading_id),
    ):
        with pytest.raises(IntegrityError):
            with database.transaction() as session:
                session.execute(statement)

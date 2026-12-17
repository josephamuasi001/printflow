"""Each file is linked to the order line it is printed for (Phase 12 M5).

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-17

- documents.order_line_id   the line of the file's own order that says how
                            it is printed (paper, colour, sides, copies,
                            extras such as lamination). Staff choose it when
                            uploading; a portal file gets the line made from
                            it. Files that existed before this migration stay
                            UNLINKED: no link is guessed.

Rules kept by the database (the services check them first, with plain
messages):

- trg_documents_line_same_order_insert / _update
      a link must point to a line of the SAME order, and a new link must
      point to a line that is not removed. A link to another customer's
      job is refused even if a bug tried it.
- trg_documents_facts_fixed (recreated with two more rules)
      a removed document's link cannot change, and a link can be moved to
      another line but never cleared.
- trg_print_attempts_state (recreated with one more rule)
      the print settings staff confirmed (requested_settings and
      settings_confirmed_at, added by 0013 and saved when the attempt is
      created) never change afterwards. print_attempts is not rebuilt.

documents is rebuilt (batch mode) so the new foreign key is named like every
other; a rebuild drops the table's triggers, so they are dropped first and
created again straight after. Startup checks that all four exist.

The downgrade refuses once any document is linked: from then on the way back
is a restore from the pre-migration backup.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: Union[str, Sequence[str], None] = "0013"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# The trigger exactly as migration 0009 created it, with room for more rules.
_FACTS = """
        CREATE TRIGGER trg_documents_facts_fixed
        BEFORE UPDATE ON documents
        WHEN NEW.id IS NOT OLD.id
          OR NEW.source IS NOT OLD.source
          OR NEW.original_name IS NOT OLD.original_name
          OR NEW.detected_type IS NOT OLD.detected_type
          OR NEW.size_bytes IS NOT OLD.size_bytes
          OR NEW.sha256 IS NOT OLD.sha256
          OR NEW.storage_key IS NOT OLD.storage_key
          OR NEW.uploaded_by_employee_id IS NOT OLD.uploaded_by_employee_id
          OR NEW.created_at IS NOT OLD.created_at
          OR (OLD.order_id IS NOT NULL AND NEW.order_id IS NOT OLD.order_id)
          OR (OLD.removed_at IS NOT NULL AND (
                NEW.removed_at IS NOT OLD.removed_at
                OR NEW.removed_by_employee_id IS NOT OLD.removed_by_employee_id
                OR NEW.removal_reason IS NOT OLD.removal_reason))
          OR (OLD.prepared_key IS NOT NULL AND (
                NEW.prepared_key IS NOT OLD.prepared_key
                OR NEW.prepared_sha256 IS NOT OLD.prepared_sha256
                OR NEW.prepared_size_bytes IS NOT OLD.prepared_size_bytes))
          OR NEW.submission_id IS NOT OLD.submission_id{extra}
        BEGIN
            SELECT RAISE(ABORT, 'a document''s facts cannot change and a removal is final');
        END
"""
_LINE_RULES = """
          OR (OLD.removed_at IS NOT NULL AND NEW.order_line_id IS NOT OLD.order_line_id)
          OR (OLD.order_line_id IS NOT NULL AND NEW.order_line_id IS NULL)"""
_NO_DELETE = """
        CREATE TRIGGER trg_documents_no_delete
        BEFORE DELETE ON documents
        BEGIN
            SELECT RAISE(ABORT, 'documents are removed, never deleted');
        END
"""
_SAME_ORDER_INSERT = """
        CREATE TRIGGER trg_documents_line_same_order_insert
        BEFORE INSERT ON documents
        WHEN NEW.order_line_id IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM order_lines
            WHERE id = NEW.order_line_id AND order_id IS NEW.order_id AND removed_at IS NULL)
        BEGIN
            SELECT RAISE(ABORT, 'a document can only be linked to an active line of its own order');
        END
"""
# A line removed AFTER the file was linked keeps the (now stale) link until
# staff relink it; a NEW link must point to an active line.
_SAME_ORDER_UPDATE = """
        CREATE TRIGGER trg_documents_line_same_order_update
        BEFORE UPDATE OF order_line_id, order_id ON documents
        WHEN NEW.order_line_id IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM order_lines
            WHERE id = NEW.order_line_id AND order_id IS NEW.order_id
              AND (removed_at IS NULL OR NEW.order_line_id IS OLD.order_line_id))
        BEGIN
            SELECT RAISE(ABORT, 'a document can only be linked to an active line of its own order');
        END
"""
_ATTEMPT_STATE = """
        CREATE TRIGGER trg_print_attempts_state
        BEFORE UPDATE ON print_attempts
        WHEN NEW.id IS NOT OLD.id
          OR NEW.document_id IS NOT OLD.document_id
          OR NEW.order_id IS NOT OLD.order_id
          OR NEW.employee_id IS NOT OLD.employee_id
          OR NEW.created_at IS NOT OLD.created_at
          OR OLD.outcome IN ('printed', 'cancelled', 'failed')
          OR (OLD.outcome = 'pending' AND NEW.outcome NOT IN ('submitted', 'cancelled', 'failed'))
          OR (OLD.outcome = 'submitted' AND NEW.outcome NOT IN ('printed', 'cancelled', 'failed'))
          OR (OLD.outcome = NEW.outcome){extra}
        BEGIN
            SELECT RAISE(ABORT, 'print attempt identity and final outcome cannot change');
        END
"""
_SETTINGS_FIXED = """
          OR NEW.requested_settings IS NOT OLD.requested_settings
          OR NEW.settings_confirmed_at IS NOT OLD.settings_confirmed_at"""
TRIGGERS = (
    "trg_documents_no_delete",
    "trg_documents_facts_fixed",
    "trg_documents_line_same_order_insert",
    "trg_documents_line_same_order_update",
)


def _drop_document_triggers(names: Sequence[str]) -> None:
    for name in names:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")


def _check_triggers(expected: Sequence[str]) -> None:
    bind = op.get_bind()
    existing = {row[0] for row in bind.execute(sa.text("SELECT name FROM sqlite_master WHERE type = 'trigger'"))}
    missing = set(expected) - existing
    if missing:
        raise RuntimeError(f"triggers missing after migration 0014: {sorted(missing)}")


def upgrade() -> None:
    _drop_document_triggers(("trg_documents_facts_fixed", "trg_documents_no_delete"))
    with op.batch_alter_table("documents", recreate="always") as batch:
        batch.add_column(sa.Column("order_line_id", sa.Uuid(), nullable=True))
        batch.create_foreign_key(
            op.f("fk_documents_order_line_id_order_lines"),
            "order_lines",
            ["order_line_id"],
            ["id"],
            ondelete="RESTRICT",
        )
        batch.create_index(op.f("ix_documents_order_line_id"), ["order_line_id"], unique=False)
    op.execute(_NO_DELETE)
    op.execute(_FACTS.format(extra=_LINE_RULES))
    op.execute(_SAME_ORDER_INSERT)
    op.execute(_SAME_ORDER_UPDATE)
    op.execute("DROP TRIGGER trg_print_attempts_state")
    op.execute(_ATTEMPT_STATE.format(extra=_SETTINGS_FIXED))
    _check_triggers((*TRIGGERS, "trg_print_attempts_state"))


def downgrade() -> None:
    # Developer tool only. Once a file is linked the way back is a restore
    # from the pre-migration backup, never a downgrade.
    bind = op.get_bind()
    if bind.execute(sa.text("SELECT count(*) FROM documents WHERE order_line_id IS NOT NULL")).scalar():
        raise RuntimeError(
            "documents are linked to order lines; refusing to downgrade (restore the pre-migration backup instead)"
        )
    _drop_document_triggers(TRIGGERS)
    with op.batch_alter_table("documents", recreate="always") as batch:
        batch.drop_index(op.f("ix_documents_order_line_id"))
        batch.drop_constraint(op.f("fk_documents_order_line_id_order_lines"), type_="foreignkey")
        batch.drop_column("order_line_id")
    op.execute(_NO_DELETE)
    op.execute(_FACTS.format(extra=""))
    op.execute("DROP TRIGGER trg_print_attempts_state")
    op.execute(_ATTEMPT_STATE.format(extra=""))
    _check_triggers(("trg_documents_no_delete", "trg_documents_facts_fixed", "trg_print_attempts_state"))

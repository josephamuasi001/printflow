"""The owner's one-time recovery code.

Created at first-run setup and shown ONCE, in the setup response only. Only
its scrypt hash is stored, in app_metadata under ``owner_recovery_code_hash``.
Using the code to regain access (which also replaces it with a new one) is
built in Milestone 2.

Format: 20 characters from Crockford's base32 alphabet (no I, L, O or U, so
nothing is easily misread), shown as XXXXX-XXXXX-XXXXX-XXXXX. That is
20 x 5 = 100 random bits.
"""

from __future__ import annotations

import secrets
from datetime import datetime

from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from backend.app.auth.passwords import hash_secret
from backend.app.models.app_metadata import AppMetadata

RECOVERY_CODE_HASH_KEY = "owner_recovery_code_hash"
ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
CODE_LENGTH = 20
GROUP_SIZE = 5

# Characters people may type for ones that are not in the alphabet.
_LOOKALIKES = str.maketrans({"O": "0", "I": "1", "L": "1"})


def new_code() -> str:
    raw = "".join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH))
    return "-".join(raw[i : i + GROUP_SIZE] for i in range(0, CODE_LENGTH, GROUP_SIZE))


def normalise_code(text: str) -> str:
    """Upper-case, drop dashes and spaces, map look-alike characters."""
    compact = "".join(text.split()).replace("-", "").upper()
    return compact.translate(_LOOKALIKES)


def hash_code(code: str) -> str:
    return hash_secret(normalise_code(code))


def store_code_hash(session: Session, code_hash: str, now: datetime) -> None:
    """Save (or replace) the recovery code hash inside the caller's transaction."""
    session.execute(
        sqlite_insert(AppMetadata)
        .values(key=RECOVERY_CODE_HASH_KEY, value=code_hash, created_at=now, updated_at=now)
        .on_conflict_do_update(index_elements=["key"], set_={"value": code_hash, "updated_at": now})
    )

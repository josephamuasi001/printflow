"""Password hashing with scrypt, and the password rules.

Stored format (everything needed to verify later is kept with the hash)::

    scrypt$<log2 N>$<r>$<p>$<salt, base64>$<hash, base64>

Why scrypt: it is deliberately slow AND memory-hungry (about 128 MiB per
hash with our parameters), which makes guessing passwords from a stolen
database expensive. It is part of Python's standard library (hashlib), so no
new dependency is needed.

Memory safety: every scrypt call in the backend goes through ``_scrypt``,
which (1) refuses to run on the asyncio event loop, (2) waits for one of
``MAX_CONCURRENT_HASHES`` slots shared by the whole process, giving up with
``HashingBusyError`` after ``HASH_WAIT_TIMEOUT_SECONDS``, and (3) passes an
explicit ``maxmem`` so OpenSSL never allocates more than expected. Stored
hashes with parameters outside ``ACCEPTED`` bounds are rejected rather than
computed, so an edited database row cannot make the backend allocate a huge
amount of memory.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import re
import secrets
import threading
import unicodedata
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from backend.app.auth import policy

SCHEME = "scrypt"
SALT_BYTES = 16
HASH_BYTES = 32


@dataclass(frozen=True)
class ScryptParams:
    log2_n: int
    r: int
    p: int

    @property
    def n(self) -> int:
        return 1 << self.log2_n

    def required_memory(self) -> int:
        """Bytes OpenSSL needs: 128 * r * (N + p + 2) (checked empirically)."""
        return 128 * self.r * (self.n + self.p + 2)


# Parameters for new hashes. Tests replace this with cheaper ones for speed
# (see tests/conftest.py); a test with the real values checks them too.
CURRENT = ScryptParams(policy.SCRYPT_LOG2_N, policy.SCRYPT_R, policy.SCRYPT_P)

# Bounds for hashes we are willing to verify.
MIN_ACCEPTED_LOG2_N = 14
MAX_ACCEPTED_LOG2_N = 17
ACCEPTED_R = 8
ACCEPTED_P = 1

# Upper limit passed to OpenSSL on every call: the most the largest accepted
# parameters need, plus 16 MiB of headroom. About 144 MiB.
MAXMEM = ScryptParams(MAX_ACCEPTED_LOG2_N, ACCEPTED_R, ACCEPTED_P).required_memory() + 16 * 1024 * 1024

# One limit for the whole process. BoundedSemaphore raises if released more
# often than acquired, which would reveal a bug instead of hiding it.
_slots = threading.BoundedSemaphore(policy.MAX_CONCURRENT_HASHES)


class HashingBusyError(RuntimeError):
    """No hashing slot became free in time. The API turns this into 503."""


class InvalidHashError(ValueError):
    """A stored hash is malformed or uses parameters outside the bounds."""


def _accepted(params: ScryptParams) -> bool:
    return (
        MIN_ACCEPTED_LOG2_N <= params.log2_n <= MAX_ACCEPTED_LOG2_N
        and params.r == ACCEPTED_R
        and params.p == ACCEPTED_P
    )


def _ensure_not_on_event_loop() -> None:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return  # good: a worker thread (FastAPI runs `def` routes in one)
    raise RuntimeError("scrypt must not run on the asyncio event loop; use a sync (def) route")


def _scrypt(secret: str, salt: bytes, params: ScryptParams) -> bytes:
    if not _accepted(params):
        raise InvalidHashError("scrypt parameters outside accepted bounds")
    _ensure_not_on_event_loop()
    if not _slots.acquire(timeout=policy.HASH_WAIT_TIMEOUT_SECONDS):
        raise HashingBusyError("Too many password checks are running; try again")
    try:
        return hashlib.scrypt(
            secret.encode("utf-8"),
            salt=salt,
            n=params.n,
            r=params.r,
            p=params.p,
            maxmem=MAXMEM,
            dklen=HASH_BYTES,
        )
    finally:
        _slots.release()


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.b64decode(text + "=" * (-len(text) % 4), validate=True)


def hash_secret(secret: str, params: ScryptParams | None = None) -> str:
    """Hash a password (or recovery code) with a new random salt."""
    params = params or CURRENT
    salt = secrets.token_bytes(SALT_BYTES)
    digest = _scrypt(secret, salt, params)
    return f"{SCHEME}${params.log2_n}${params.r}${params.p}${_b64(salt)}${_b64(digest)}"


def parse_hash(stored: str) -> tuple[ScryptParams, bytes, bytes]:
    parts = stored.split("$")
    if len(parts) != 6 or parts[0] != SCHEME:
        raise InvalidHashError("not a PrintFlow scrypt hash")
    try:
        params = ScryptParams(int(parts[1]), int(parts[2]), int(parts[3]))
        salt, digest = _unb64(parts[4]), _unb64(parts[5])
    except ValueError as error:
        raise InvalidHashError("malformed scrypt hash") from error
    if not _accepted(params) or len(salt) != SALT_BYTES or len(digest) != HASH_BYTES:
        raise InvalidHashError("scrypt hash outside accepted bounds")
    return params, salt, digest


def verify_secret(secret: str, stored: str) -> bool:
    """True if ``secret`` matches ``stored``. Malformed hashes never match."""
    try:
        params, salt, expected = parse_hash(stored)
    except InvalidHashError:
        # Still spend the same effort, so a broken row is not distinguishable
        # by timing from a wrong password.
        dummy_verify(secret)
        return False
    return hmac.compare_digest(_scrypt(secret, salt, params), expected)


def needs_rehash(stored: str) -> bool:
    """True if the hash was made with parameters other than CURRENT."""
    try:
        params, _salt, _digest = parse_hash(stored)
    except InvalidHashError:
        return True
    return params != CURRENT


_DUMMY_SALT = secrets.token_bytes(SALT_BYTES)
_DUMMY_DIGEST = secrets.token_bytes(HASH_BYTES)


def dummy_verify(secret: str) -> None:
    """Do the work of one verification with CURRENT parameters, then discard it.

    Used when there is no real hash to check (unknown, locked or archived
    account) so those cases cost the same scrypt work, through the same
    concurrency limit, as checking a wrong password.
    """
    hmac.compare_digest(_scrypt(secret, _DUMMY_SALT, CURRENT), _DUMMY_DIGEST)


# --- Password rules ----------------------------------------------------------

COMMON_PASSWORDS_FILE = Path(__file__).with_name("wordlists") / "common-passwords.txt"

# Whole-password patterns that are too predictable (checked after
# normalising, against each sequence and its reverse).
_SEQUENCES = (
    "abcdefghijklmnopqrstuvwxyz",
    "01234567890",
    "qwertyuiopasdfghjklzxcvbnm",
    "1qaz2wsx3edc4rfv5tgb6yhn7ujm8ik9ol0p",
)
_BANNED_WORDS = ("password", "printflow")
MIN_DISTINCT_CHARACTERS = 4


def normalise(text: str) -> str:
    """Compare passwords case-insensitively and after Unicode normalisation."""
    return unicodedata.normalize("NFKC", text).casefold()


@cache
def common_passwords() -> frozenset[str]:
    """The bundled list (already normalised, all 10+ characters)."""
    text = COMMON_PASSWORDS_FILE.read_text(encoding="utf-8")
    return frozenset(line.rstrip("\r") for line in text.split("\n") if line.strip())


@dataclass(frozen=True)
class PasswordProblem:
    code: str
    message: str


def _is_sequence(value: str) -> bool:
    for sequence in _SEQUENCES:
        if value in sequence or value in sequence[::-1]:
            return True
    return False


def password_problems(password: str, *, username: str = "", full_name: str = "") -> list[PasswordProblem]:
    """Reasons a new password is not acceptable (empty list = acceptable).

    The messages never repeat the password itself.
    """
    problems: list[PasswordProblem] = []
    if len(password) < policy.PASSWORD_MIN_LENGTH:
        problems.append(
            PasswordProblem("too_short", f"Use at least {policy.PASSWORD_MIN_LENGTH} characters.")
        )
    if len(password) > policy.PASSWORD_MAX_LENGTH:
        problems.append(
            PasswordProblem("too_long", f"Use at most {policy.PASSWORD_MAX_LENGTH} characters.")
        )
    value = normalise(password)
    compact = re.sub(r"\s+", "", value)

    if value in common_passwords() or compact in common_passwords():
        problems.append(PasswordProblem("common", "This password is too common and easy to guess."))
    if len(set(compact)) < MIN_DISTINCT_CHARACTERS or _is_sequence(compact):
        problems.append(PasswordProblem("predictable", "Avoid repeated or sequential characters."))
    if any(word in compact for word in _BANNED_WORDS):
        problems.append(PasswordProblem("contains_banned_word", 'Do not use "password" or "printflow".'))

    personal = [normalise(username)] if len(username) >= 3 else []
    # Name parts of 4+ letters: shorter ones ("Ama", "Kofi" is 4) would reject
    # too many unrelated passwords.
    name_parts = [normalise(part) for part in full_name.split() if len(part) >= 4]
    if len(name_parts) > 1:
        personal.append("".join(name_parts))
    personal.extend(name_parts)
    if any(item and item in compact for item in personal):
        problems.append(PasswordProblem("contains_personal_info", "Do not include your username or name."))
    return problems

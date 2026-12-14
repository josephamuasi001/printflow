"""Password hashing (scrypt), the concurrency limit and the password rules."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import re
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from backend.app.auth import passwords, policy
from backend.app.auth.passwords import (
    HashingBusyError,
    InvalidHashError,
    ScryptParams,
    hash_secret,
    needs_rehash,
    parse_hash,
    password_problems,
    verify_secret,
)

PRODUCTION = ScryptParams(17, 8, 1)


# --- hash format and verification ---------------------------------------------------


def test_hash_records_scheme_parameters_and_salt() -> None:
    stored = hash_secret("Kente-weaver-Accra-42")
    scheme, log2_n, r, p, salt, digest = stored.split("$")
    assert (scheme, log2_n, r, p) == ("scrypt", "14", "8", "1")  # tests use N=2**14
    assert len(base64.b64decode(salt + "==")) == 16
    assert len(base64.b64decode(digest + "=")) == 32


def test_verify_accepts_right_and_rejects_wrong_password() -> None:
    stored = hash_secret("Kente-weaver-Accra-42")
    assert verify_secret("Kente-weaver-Accra-42", stored)
    assert not verify_secret("kente-weaver-accra-42", stored)  # case matters for the real check
    assert not verify_secret("", stored)


def test_each_hash_gets_a_new_salt() -> None:
    first, second = hash_secret("same password here"), hash_secret("same password here")
    assert first != second
    assert first.split("$")[4] != second.split("$")[4]


def test_outdated_parameters_need_rehash(monkeypatch: pytest.MonkeyPatch) -> None:
    stored = hash_secret("Kente-weaver-Accra-42")
    assert not needs_rehash(stored)
    monkeypatch.setattr(passwords, "CURRENT", ScryptParams(15, 8, 1))
    assert needs_rehash(stored)
    assert verify_secret("Kente-weaver-Accra-42", stored)  # old hashes still verify


@pytest.mark.parametrize(
    "stored",
    [
        "",
        "not-a-hash",
        "bcrypt$14$8$1$AAAA$BBBB",
        "scrypt$14$8$1$!!!$!!!",
        "scrypt$20$8$1$AAAAAAAAAAAAAAAAAAAAAA$AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",  # N too big
        "scrypt$14$16$1$AAAAAAAAAAAAAAAAAAAAAA$AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",  # r not allowed
    ],
)
def test_malformed_or_out_of_bounds_hashes_never_match(stored: str) -> None:
    with pytest.raises(InvalidHashError):
        parse_hash(stored)
    assert verify_secret("anything at all", stored) is False


def test_out_of_bounds_parameters_are_never_computed(monkeypatch: pytest.MonkeyPatch) -> None:
    """An edited database row must not make the backend allocate huge memory."""
    seen: list[int] = []
    real = hashlib.scrypt

    def spy(*args: Any, **kwargs: Any) -> bytes:
        seen.append(kwargs["n"])
        return real(*args, **kwargs)

    monkeypatch.setattr(passwords.hashlib, "scrypt", spy)
    verify_secret("x", "scrypt$24$8$1$AAAAAAAAAAAAAAAAAAAAAA$AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA")
    assert seen == [1 << 14]  # only the dummy check at CURRENT cost


# --- memory limit -------------------------------------------------------------


def test_maxmem_covers_production_parameters_with_headroom() -> None:
    required = PRODUCTION.required_memory()
    assert required == 128 * 8 * ((1 << 17) + 1 + 2)  # ~128 MiB
    assert passwords.MAXMEM >= required + 16 * 1024 * 1024
    assert passwords.MAXMEM < 256 * 1024 * 1024


def test_every_scrypt_call_passes_maxmem(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []
    real = hashlib.scrypt

    def spy(*args: Any, **kwargs: Any) -> bytes:
        calls.append(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(passwords.hashlib, "scrypt", spy)
    stored = hash_secret("Kente-weaver-Accra-42")
    verify_secret("Kente-weaver-Accra-42", stored)
    passwords.dummy_verify("whatever")
    assert len(calls) == 3
    assert all(call["maxmem"] == passwords.MAXMEM for call in calls)


@pytest.mark.real_scrypt
def test_production_parameters_work_within_maxmem() -> None:
    assert passwords.CURRENT == PRODUCTION
    started = time.perf_counter()
    stored = hash_secret("Kente-weaver-Accra-42")
    elapsed = time.perf_counter() - started
    assert stored.startswith("scrypt$17$8$1$")
    assert verify_secret("Kente-weaver-Accra-42", stored)
    # Sanity bound only (machines vary): it must be deliberately slow.
    assert elapsed > 0.05


@pytest.mark.real_scrypt
def test_openssl_refuses_production_parameters_without_enough_maxmem() -> None:
    """Proves maxmem is meaningful: just under the requirement fails."""
    with pytest.raises(ValueError):
        hashlib.scrypt(b"x", salt=b"s" * 16, n=PRODUCTION.n, r=8, p=1, maxmem=PRODUCTION.required_memory() - 1)


# --- concurrency limit and event loop -----------------------------------------------


def test_at_most_two_hashes_run_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    active = 0
    peak = 0
    lock = threading.Lock()

    def slow_scrypt(*_args: Any, **kwargs: Any) -> bytes:
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.15)
        with lock:
            active -= 1
        return b"\0" * kwargs["dklen"]

    monkeypatch.setattr(passwords.hashlib, "scrypt", slow_scrypt)
    threads = [threading.Thread(target=hash_secret, args=(f"password number {i}",)) for i in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert peak == policy.MAX_CONCURRENT_HASHES == 2


def test_waiting_too_long_for_a_slot_raises_busy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(policy, "HASH_WAIT_TIMEOUT_SECONDS", 0.2)
    taken = [passwords._slots.acquire(timeout=1) for _ in range(policy.MAX_CONCURRENT_HASHES)]
    try:
        assert all(taken)
        started = time.perf_counter()
        with pytest.raises(HashingBusyError):
            hash_secret("Kente-weaver-Accra-42")
        assert 0.15 < time.perf_counter() - started < 2
    finally:
        for _ in taken:
            passwords._slots.release()
    assert hash_secret("Kente-weaver-Accra-42")  # slots are free again


def test_scrypt_refuses_to_run_on_the_event_loop() -> None:
    async def on_loop() -> None:
        hash_secret("Kente-weaver-Accra-42")

    with pytest.raises(RuntimeError, match="event loop"):
        asyncio.run(on_loop())


# --- password rules ---------------------------------------------------------------


def _codes(password: str, **kwargs: str) -> set[str]:
    return {problem.code for problem in password_problems(password, **kwargs)}


@pytest.mark.parametrize(
    "password",
    ["Kente-weaver-Accra-42", "my printer jams on tuesdays", "Osu castle 1652 blue", "ÉcoleNormale-Kumasi"],
)
def test_reasonable_passwords_are_accepted(password: str) -> None:
    assert password_problems(password, username="kwame", full_name="Kwame Boateng") == []


def test_minimum_length_is_ten() -> None:
    assert _codes("Ab1-xyz-q") == {"too_short"}  # 9 characters
    assert "too_short" not in _codes("Ab1-xyz-qr")  # 10


def test_maximum_length() -> None:
    assert "too_long" in _codes("x7-" * 50)


@pytest.mark.parametrize("password", ["basketball", "BasketBall", "qwertyuiop", "1q2w3e4r5t", "password12"])
def test_common_passwords_are_rejected_case_insensitively(password: str) -> None:
    assert "common" in _codes(password)


@pytest.mark.parametrize("password", ["aaaaaaaaaaaa", "abababababab", "abcdefghijkl", "9876543210", "lkjhgfdsapo"])
def test_repeated_or_sequential_passwords_are_rejected(password: str) -> None:
    assert "predictable" in _codes(password)


@pytest.mark.parametrize("password", ["MyPassword-2026x", "printflow-shop-9"])
def test_banned_words_are_rejected(password: str) -> None:
    assert "contains_banned_word" in _codes(password)


@pytest.mark.parametrize("password", ["kwame.b-shop-2026", "Boateng-family-9", "kwameboateng77"])
def test_username_and_name_are_rejected(password: str) -> None:
    assert "contains_personal_info" in _codes(password, username="kwame.b", full_name="Kwame Boateng")


def test_problem_messages_never_repeat_the_password() -> None:
    password = "basketball"
    for problem in password_problems(password, username="basketball"):
        assert password not in problem.message.lower()


# --- the bundled common-password list ----------------------------------------------------

DATA_DIR = Path(passwords.__file__).with_name("wordlists")


def _recorded_sha256() -> str:
    readme = (DATA_DIR / "README.md").read_text(encoding="utf-8")
    match = re.search(r"Bundled file SHA-256 \(LF line endings\): `([0-9a-f]{64})`", readme)
    assert match, "README must record the bundled file's SHA-256"
    return match.group(1)


def test_common_password_list_matches_its_recorded_provenance() -> None:
    raw = (DATA_DIR / "common-passwords.txt").read_bytes().replace(b"\r\n", b"\n")
    assert hashlib.sha256(raw).hexdigest() == _recorded_sha256()


def test_common_password_list_is_filtered_and_normalised() -> None:
    entries = passwords.common_passwords()
    assert len(entries) == 9126
    assert all(len(entry) >= policy.PASSWORD_MIN_LENGTH for entry in entries)
    assert all(entry == passwords.normalise(entry) for entry in entries)

"""Authentication rules agreed for PrintFlow Version 1.

Business decisions (from the Phase 4 review) live here, in one place, so a
future change is a one-line edit with an obvious test to update.
"""

from __future__ import annotations

from datetime import timedelta

# --- Account lockout (business decision) -----------------------------------
# 5 consecutive failed sign-ins lock the account for 15 minutes, counted from
# the moment it locks. Attempts during the lock do not extend it. An admin can
# unlock early (Milestone 2).
MAX_FAILED_LOGINS = 5
LOCKOUT_DURATION = timedelta(minutes=15)

# --- Sessions (business decision) ------------------------------------------
SESSION_IDLE_TIMEOUT = timedelta(minutes=15)
SESSION_ABSOLUTE_LIFETIME = timedelta(hours=12)

# Technical: last_seen_at is written at most this often, so an active user
# does not cause a database write on every request. The effect is that the
# idle limit can end a session up to this much EARLIER than 15 minutes after
# the last request, never later.
LAST_SEEN_WRITE_INTERVAL = timedelta(minutes=1)

# --- Passwords (business decision) -----------------------------------------
# Minimum 10 characters, no forced character mixes, no forced rotation,
# common and weak passwords rejected.
PASSWORD_MIN_LENGTH = 10
# Technical limit (not a business rule): bounds the work done per request.
PASSWORD_MAX_LENGTH = 128

# --- scrypt (approved technical choice) ------------------------------------
# N = 2**17, r = 8, p = 1 needs 128 * r * (N + p + 2) bytes, about 128 MiB,
# and takes roughly 0.5-1 s on the shop PC.
SCRYPT_LOG2_N = 17
SCRYPT_R = 8
SCRYPT_P = 1

# At most this many scrypt computations run at the same time in the whole
# backend process (2 x 128 MiB). Further requests wait their turn.
MAX_CONCURRENT_HASHES = 2
# A request that cannot start hashing within this time gets 503 "busy".
HASH_WAIT_TIMEOUT_SECONDS = 10.0

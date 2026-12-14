"""Employee authentication and authorisation (Phase 4).

- policy.py       the agreed business rules, as named constants
- roles.py        roles, permissions and the one role -> permission map
- passwords.py    scrypt hashing, the concurrency limit, password rules
- sessions.py     employee session tokens, idle and absolute expiry
- dependencies.py the access markers every API route must use
- recovery.py     the one-time owner recovery code

All checks run in FastAPI. React only receives the employee's permission
list so it can decide which screens to show.
"""

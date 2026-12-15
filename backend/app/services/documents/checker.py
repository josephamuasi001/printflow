"""The file-checking process: ``python -m backend.app.services.documents.checker <path> <type>``.

Started by isolation.py for each upload. It prints exactly one line of JSON
(analysis.analyse's verdict) on its own stdout and exits. Everything else
that anything in this process might print (MuPDF writes warnings at the C
level) is sent to the null device first, so it cannot corrupt the verdict.

The packaged app starts the same code with ``printflow-backend.exe
--check-file <path> <type>`` (see backend/app/__main__.py).
"""

from __future__ import annotations

import json
import os
import sys

CHECK_FILE_FLAG = "--check-file"


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        return 2
    path, expected_type = argv
    # Keep a private copy of stdout for the verdict, then silence fd 1 and 2.
    verdict = os.fdopen(os.dup(1), "wb")
    null = os.open(os.devnull, os.O_WRONLY)
    os.dup2(null, 1)
    os.dup2(null, 2)
    sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115

    from backend.app.services.documents import analysis  # noqa: PLC0415

    result = analysis.analyse(path, expected_type)
    verdict.write(json.dumps(result).encode("utf-8"))
    verdict.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

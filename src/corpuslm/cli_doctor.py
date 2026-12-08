"""Read-only database diagnostics for the corpuslm command line."""

from __future__ import annotations

import os
from pathlib import Path

from . import db


class DoctorError(Exception):
    pass


def doctor(path: Path) -> dict:
    """Read-only checks of the database at `path`. Never creates or migrates it."""
    if not path.is_file():
        raise DoctorError(f"{path} does not exist; nothing was created")
    found = db.inspect(path)
    version, integrity = found["user_version"], found["integrity_check"]
    problems = []
    if version > db.USER_VERSION:
        problems.append(f"schema version {version} is newer than this corpuslm ({db.USER_VERSION})")
    elif version < db.USER_VERSION:
        problems.append(
            f"schema version {version} is older than {db.USER_VERSION}; "
            "the next writer that opens it upgrades it"
        )
    if integrity != "ok":
        problems.append(f"integrity_check: {integrity}")
    return {
        "verb": "doctor",
        "ok": not problems,
        "path": str(path),
        "realpath": os.path.realpath(path),
        "user_version": version,
        "code_user_version": db.USER_VERSION,
        "journal_mode": found["journal_mode"],
        "integrity_check": integrity,
        "tables": found["tables"],
        "problems": problems,
    }

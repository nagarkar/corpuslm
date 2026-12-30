"""Stored JSON decoding, independent of database connections and schema setup."""

from __future__ import annotations

import json
from typing import Any


class CorruptValue(ValueError):
    """A stored JSON value that does not parse: bad data is never read as a default."""


def loads(value: str | None, default: Any) -> Any:
    """A stored JSON value. NULL (None) is an honest absence and reads as
    `default`; anything else must parse, and a value that does not raises
    CorruptValue naming it (coding.md, "Failure": no default on bad data)."""
    if value is None:
        return default
    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError) as error:
        raise CorruptValue(f"stored JSON does not parse ({error}): {str(value)[:80]!r}") from error

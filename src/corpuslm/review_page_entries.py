"""Source headings, recording times and durations for review page entries."""

from __future__ import annotations

from datetime import datetime


def _duration(seconds: object) -> str:
    """A length a person reads: `45 s`, `10 min`, `2 h 21 min`; empty when unknown."""
    if not isinstance(seconds, int | float) or seconds <= 0:
        return ""
    minutes = int(seconds) // 60
    if minutes < 1:
        return f"{int(seconds)} s"
    if minutes < 60:
        return f"{minutes} min"
    return f"{minutes // 60} h {minutes % 60} min"


def _source_entry(source: dict) -> dict:
    """One source as an entry of the page: its heading (the title, else its time and id), the
    time it was recorded as its own clock read (`Sat 2026-10-03 09:14`), a number to sort by
    (seconds since 1970; 0 when the time cannot be read) and its length."""
    try:
        moment = datetime.fromisoformat(str(source.get("published_at") or ""))
    except ValueError:
        moment = None
    recorded = moment.strftime("%a %Y-%m-%d %H:%M") if moment else ""
    fallback = " · ".join(part for part in (recorded, source["id"]) if part)
    return {
        "id": source["id"],
        "heading": (source.get("title") or "").strip() or fallback,
        "recorded": recorded,
        "sort": moment.timestamp() if moment else 0,
        "duration": _duration(source.get("duration_seconds")),
    }

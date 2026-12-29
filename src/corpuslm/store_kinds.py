"""Source-kind query filters used by the repository."""

from __future__ import annotations

from collections.abc import Sequence


Kinds = str | Sequence[str] | None  # one source kind, several (ytlm's three), or every kind


def _kind_in(kind: Kinds, column: str = "kind") -> tuple[str, list]:
    """`column IN (?, ...)` and its arguments for one kind or several; ("", []) for every kind."""
    if not kind:
        return "", []
    kinds = [kind] if isinstance(kind, str) else list(kind)
    return f"{column} IN ({', '.join('?' for _ in kinds)})", kinds


def _of_kind(kind: Kinds) -> tuple[str, list]:
    """WHERE clause (corpora aliased `c`) keeping the corpora a tool of source kind `kind` (or
    of any of several kinds) reads: those with no members yet and those with at least one member
    of such a kind. A corpus made only of another kind's sources (beelm's, for ytlm) is left
    out."""
    if kind is None:
        return "", []
    clause, kinds = _kind_in(kind, "v.kind")
    return (
        "WHERE NOT EXISTS (SELECT 1 FROM corpus_members m WHERE m.corpus_id = c.id) "
        "OR EXISTS (SELECT 1 FROM corpus_members m JOIN sources v ON v.id = m.source_id "
        f"WHERE m.corpus_id = c.id AND {clause}) ",
        kinds,
    )

"""Storage layer: the SQLite connection, the schema and its migrations
(pipeline-and-surfaces.md, "Storage"; every table, column and rule is
mirrored in docs/design/storage-schema.md, and a test fails when the two
differ).

Every catalog table carries the authorlm KnowledgeObject base: id, version,
created_at, created_by, schema_version, metadata. Four kinds of history,
one per kind of table (architecture.md, "History and identity"):

- master data (sources, corpora, memberships and their lists, and the review answers not yet
  landed) is mutable; every changed field is written to `change_log` by trigger;
- decisions and evidence (review and speaker verdicts, the correction
  memory, fetch attempts, the change log itself) are append-only: a
  trigger aborts any UPDATE or DELETE, and the newest row for a slot is
  the one in force (the `vw_current_*` views);
- `runs` holds one row per pipeline run (`ytlm run`), opened and closed once;
- derived state (artifacts, segments and their FTS5 index, the model's suggestions) and
  coordination (locks) are rebuilt or deleted freely and carry no history.

Nothing outside this module and `store.py` (the Repository) speaks SQL.
The schema version is `PRAGMA user_version`; an older database is backed
up, verified, and upgraded in place in one transaction on open.
"""

from __future__ import annotations

import getpass
import json
import os
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import SCHEMA_VERSION, clock
from .identity import canonical_sha256  # noqa: F401  (re-exported: db.canonical_sha256)

# PRAGMA user_version of the schema below. 0 is a database made before the
# version was tracked (the v1 schema, frozen in tests/fixtures/schema_v1.sql).
USER_VERSION = 19

BACKUPS_DIRNAME = "backups"
# How many verified backups `<workspace>/backups/` keeps (owner ruling
# 2026-10-03: "keep the newest three"); older ones made here are deleted
# after a new one passes integrity_check. Other files there are left alone.
BACKUPS_KEPT = 3

KNOWLEDGE_OBJECT_COLUMNS = """
    id TEXT PRIMARY KEY NOT NULL,
    version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    metadata TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(metadata))
"""

REVIEW_ANSWERS_TABLE = f"""CREATE TABLE IF NOT EXISTS review_answers (
    {KNOWLEDGE_OBJECT_COLUMNS},
    corpus_id TEXT NOT NULL REFERENCES corpora(id),
    card_id TEXT NOT NULL CHECK (card_id <> ''),
    verdict TEXT NOT NULL,
    answered_at TEXT NOT NULL CHECK (answered_at <> ''),
    UNIQUE (corpus_id, card_id)
) STRICT;
"""

# Derived state: the AI cleanup's top suggestion for each ambiguity, read from the model
# cleanup artifact (`Store.replace_model_suggestions`). One row per (source, review key); the
# candidates are rows of their own, in the model's order.
MODEL_SUGGESTIONS_TABLES = f"""CREATE TABLE IF NOT EXISTS model_suggestions (
    {KNOWLEDGE_OBJECT_COLUMNS},
    source_id TEXT NOT NULL REFERENCES sources(id),
    key TEXT NOT NULL CHECK (key <> ''),
    span_norm TEXT NOT NULL,
    suggestion TEXT NOT NULL,
    suggestion_probability REAL
        CHECK (suggestion_probability IS NULL OR suggestion_probability BETWEEN 0 AND 1),
    model TEXT NOT NULL DEFAULT '',
    artifact_sha256 TEXT NOT NULL CHECK (length(artifact_sha256) = 64),
    UNIQUE (source_id, key)
) STRICT;

CREATE TABLE IF NOT EXISTS model_suggestion_candidates (
    {KNOWLEDGE_OBJECT_COLUMNS},
    suggestion_id TEXT NOT NULL REFERENCES model_suggestions(id),
    position INTEGER NOT NULL CHECK (position >= 0),
    candidate TEXT NOT NULL,
    probability REAL CHECK (probability IS NULL OR probability BETWEEN 0 AND 1),
    UNIQUE (suggestion_id, position)
) STRICT;
"""

# Tracked feeds: the playlists and channels the owner follows as inboxes (nagarkar/ytlm#21), and
# the videos skipped from a scan. A feed is never a corpus; a video's own `source_feeds` rows say
# which feeds it was found through.
FEEDS_TABLES = f"""CREATE TABLE IF NOT EXISTS feeds (
    {KNOWLEDGE_OBJECT_COLUMNS},
    feed_id TEXT NOT NULL UNIQUE CHECK (feed_id <> ''),
    kind TEXT NOT NULL CHECK (kind IN ('playlist', 'channel')),
    title TEXT NOT NULL DEFAULT '',
    last_scanned_at TEXT
) STRICT;

CREATE TABLE IF NOT EXISTS source_skips (
    {KNOWLEDGE_OBJECT_COLUMNS},
    source_id TEXT NOT NULL UNIQUE CHECK (source_id <> ''),
    feed_id TEXT REFERENCES feeds(feed_id),
    title TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL CHECK (reason <> ''),
    skipped_at TEXT NOT NULL CHECK (skipped_at <> ''),
    lifted_at TEXT
) STRICT;
"""

# The cleaned transcripts' segments and their full-text index (schema 8): the best transcript of a
# source whose raw utterances live in `segments` (Bee's), searched without ever overwriting them.
CLEANED_SEGMENTS_TABLES = """CREATE TABLE IF NOT EXISTS cleaned_segments (
    rowid INTEGER PRIMARY KEY,
    source_id TEXT NOT NULL REFERENCES sources(id),
    position INTEGER NOT NULL CHECK (position >= 0),
    start_seconds REAL NOT NULL CHECK (start_seconds >= 0),
    end_seconds REAL NOT NULL CHECK (end_seconds >= start_seconds),
    speaker TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL,
    UNIQUE (source_id, position)
) STRICT;

CREATE VIRTUAL TABLE IF NOT EXISTS cleaned_segments_fts USING fts5(
    text, source_id UNINDEXED,
    content='cleaned_segments', content_rowid='rowid',
    tokenize='unicode61'
);
"""

CLEANED_SEGMENTS_TRIGGERS = """CREATE TRIGGER IF NOT EXISTS cleaned_segments_ai
AFTER INSERT ON cleaned_segments BEGIN
    INSERT INTO cleaned_segments_fts(rowid, text, source_id)
        VALUES (new.rowid, new.text, new.source_id);
END;
CREATE TRIGGER IF NOT EXISTS cleaned_segments_ad
AFTER DELETE ON cleaned_segments BEGIN
    INSERT INTO cleaned_segments_fts(cleaned_segments_fts, rowid, text, source_id)
        VALUES ('delete', old.rowid, old.text, old.source_id);
END;
CREATE TRIGGER IF NOT EXISTS cleaned_segments_au
AFTER UPDATE ON cleaned_segments BEGIN
    INSERT INTO cleaned_segments_fts(cleaned_segments_fts, rowid, text, source_id)
        VALUES ('delete', old.rowid, old.text, old.source_id);
    INSERT INTO cleaned_segments_fts(rowid, text, source_id)
        VALUES (new.rowid, new.text, new.source_id);
END;"""

# The full English transcript of a source not spoken only in English (schema 19): one row for each
# row of `segments`, same position and times. A stretch spoken in English is copied unchanged; any
# other is translated. `segments.language` says which. An English-only source has no rows here.
ENGLISH_SEGMENTS_TABLES = """CREATE TABLE IF NOT EXISTS english_segments (
    rowid INTEGER PRIMARY KEY,
    source_id TEXT NOT NULL REFERENCES sources(id),
    position INTEGER NOT NULL CHECK (position >= 0),
    start_seconds REAL NOT NULL CHECK (start_seconds >= 0),
    end_seconds REAL NOT NULL CHECK (end_seconds >= start_seconds),
    speaker TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL,
    UNIQUE (source_id, position)
) STRICT;

CREATE VIRTUAL TABLE IF NOT EXISTS english_segments_fts USING fts5(
    text, source_id UNINDEXED,
    content='english_segments', content_rowid='rowid',
    tokenize='unicode61'
);
"""

ENGLISH_SEGMENTS_TRIGGERS = """CREATE TRIGGER IF NOT EXISTS english_segments_ai
AFTER INSERT ON english_segments BEGIN
    INSERT INTO english_segments_fts(rowid, text, source_id)
        VALUES (new.rowid, new.text, new.source_id);
END;
CREATE TRIGGER IF NOT EXISTS english_segments_ad
AFTER DELETE ON english_segments BEGIN
    INSERT INTO english_segments_fts(english_segments_fts, rowid, text, source_id)
        VALUES ('delete', old.rowid, old.text, old.source_id);
END;
CREATE TRIGGER IF NOT EXISTS english_segments_au
AFTER UPDATE ON english_segments BEGIN
    INSERT INTO english_segments_fts(english_segments_fts, rowid, text, source_id)
        VALUES ('delete', old.rowid, old.text, old.source_id);
    INSERT INTO english_segments_fts(rowid, text, source_id)
        VALUES (new.rowid, new.text, new.source_id);
END;"""

# The `sources` table, a constant of its own: the v8 -> v9 step rebuilds it under another name
# (a CHECK cannot be altered in place).
CLAIM_KINDS = (
    "assertion",
    "definition",
    "example",
    "story",
    "question",
    "prediction",
    "disagreement",
    "directive",  # an instruction or commitment the owner spoke (corpuslm.claims, Bee prompt)
)

# Whom a directive addresses: `computer` when Computer is to act on it (an utterance addressed to
# the wake word "Computer", guidance, or a plain instruction spoken alone; for computerlm), `self`
# for a note to the owner (a first-person promise). Decided by corpuslm.directives. NULL on every
# other claim kind.
DIRECTIVE_ADDRESSEES = ("computer", "self")

# The claims of a source (corpuslm.claims): derived state, rebuilt whole per source.
CLAIMS_TABLE = f"""CREATE TABLE IF NOT EXISTS claims (
    {KNOWLEDGE_OBJECT_COLUMNS},
    source_id TEXT NOT NULL REFERENCES sources(id),
    position INTEGER NOT NULL CHECK (position >= 0),
    section INTEGER NOT NULL CHECK (section >= 0),
    segments TEXT NOT NULL CHECK (json_valid(segments)),
    text TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ({", ".join(f"'{kind}'" for kind in CLAIM_KINDS)})),
    speaker TEXT NOT NULL DEFAULT '',
    build_key TEXT NOT NULL,
    run_id TEXT NOT NULL DEFAULT '',
    addressee TEXT CHECK (addressee IS NULL OR addressee IN ('computer', 'self')),
    heard TEXT,
    UNIQUE (source_id, position)
) STRICT;

CREATE INDEX IF NOT EXISTS claims_source ON claims (source_id);
"""

# Directive verdicts (corpuslm.directives): the owner's ruling on a directive claim, append-only,
# keyed by the directive's subject (source, the words as heard, the addressee) so a rebuild
# that extracts the same directive keeps its ruling.
DIRECTIVES_TABLES = f"""CREATE TABLE IF NOT EXISTS directive_verdicts (
    {KNOWLEDGE_OBJECT_COLUMNS},
    source_id TEXT NOT NULL REFERENCES sources(id),
    subject_sha256 TEXT NOT NULL CHECK (length(subject_sha256) = 64),
    verdict TEXT NOT NULL CHECK (verdict IN ('confirm', 'decline')),
    source TEXT NOT NULL DEFAULT 'phone page' CHECK (source IN ('review file', 'phone page')),
    applied_at TEXT NOT NULL
) STRICT;

CREATE INDEX IF NOT EXISTS directive_verdicts_slot
    ON directive_verdicts (source_id, subject_sha256);
"""

DIRECTIVES_VIEW = """
CREATE VIEW IF NOT EXISTS vw_current_directive_verdicts AS
SELECT * FROM directive_verdicts
WHERE rowid IN (SELECT max(rowid) FROM directive_verdicts GROUP BY source_id, subject_sha256);
"""

# Concepts (corpuslm.concepts): the lexicon derived from claims. `concepts` and `claim_concepts`
# are derived state, rebuilt by the concept pass; `concept_verdicts` are the owner's rulings on
# boundary cases, append-only.
CONCEPTS_TABLES = f"""CREATE TABLE IF NOT EXISTS concepts (
    {KNOWLEDGE_OBJECT_COLUMNS},
    key TEXT NOT NULL UNIQUE,
    label TEXT NOT NULL,
    alternates TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(alternates)),
    definition TEXT NOT NULL DEFAULT '',
    section_count INTEGER NOT NULL DEFAULT 0 CHECK (section_count >= 0),
    claim_count INTEGER NOT NULL DEFAULT 0 CHECK (claim_count >= 0),
    source_count INTEGER NOT NULL DEFAULT 0 CHECK (source_count >= 0)
) STRICT;

CREATE TABLE IF NOT EXISTS claim_concepts (
    claim_id TEXT NOT NULL REFERENCES claims(id) ON DELETE CASCADE,
    concept_id TEXT NOT NULL REFERENCES concepts(id),
    build_key TEXT NOT NULL,
    UNIQUE (claim_id, concept_id)
) STRICT;

CREATE INDEX IF NOT EXISTS claim_concepts_concept ON claim_concepts (concept_id);

CREATE TABLE IF NOT EXISTS concept_verdicts (
    {KNOWLEDGE_OBJECT_COLUMNS},
    concept_id TEXT NOT NULL REFERENCES concepts(id),
    verdict TEXT NOT NULL CHECK (verdict IN ('in', 'out')),
    source TEXT NOT NULL DEFAULT 'phone page' CHECK (source IN ('review file', 'phone page')),
    applied_at TEXT NOT NULL
) STRICT;

CREATE INDEX IF NOT EXISTS concept_verdicts_slot ON concept_verdicts (concept_id);
"""

CONCEPTS_VIEW = """
CREATE VIEW IF NOT EXISTS vw_current_concept_verdicts AS
SELECT * FROM concept_verdicts
WHERE rowid IN (SELECT max(rowid) FROM concept_verdicts GROUP BY concept_id);
"""

# Moments (corpuslm.moments): the building block of monologues. `moments` is derived state (the
# model's proposals, rebuilt per source; imported ones kept until re-imported); `moment_verdicts`
# are the owner's rulings, append-only, keyed by the moment's subject (source and span) so a
# rebuild that proposes the same span keeps its ruling.
MOMENTS_TABLES = f"""CREATE TABLE IF NOT EXISTS moments (
    {KNOWLEDGE_OBJECT_COLUMNS},
    source_id TEXT NOT NULL REFERENCES sources(id),
    first_position INTEGER NOT NULL CHECK (first_position >= 0),
    last_position INTEGER NOT NULL CHECK (last_position >= first_position),
    insight TEXT NOT NULL,
    origin TEXT NOT NULL CHECK (origin IN ('import', 'model')),
    subject_sha256 TEXT NOT NULL CHECK (length(subject_sha256) = 64),
    build_key TEXT NOT NULL DEFAULT '',
    UNIQUE (source_id, subject_sha256)
) STRICT;

CREATE INDEX IF NOT EXISTS moments_source ON moments (source_id);

CREATE TABLE IF NOT EXISTS moment_verdicts (
    {KNOWLEDGE_OBJECT_COLUMNS},
    source_id TEXT NOT NULL REFERENCES sources(id),
    subject_sha256 TEXT NOT NULL CHECK (length(subject_sha256) = 64),
    verdict TEXT NOT NULL CHECK (verdict IN ('approved', 'declined')),
    source TEXT NOT NULL DEFAULT 'phone page' CHECK (source IN ('review file', 'phone page')),
    applied_at TEXT NOT NULL
) STRICT;

CREATE INDEX IF NOT EXISTS moment_verdicts_slot ON moment_verdicts (source_id, subject_sha256);
"""

MOMENTS_VIEW = """
CREATE VIEW IF NOT EXISTS vw_current_moment_verdicts AS
SELECT * FROM moment_verdicts
WHERE rowid IN (SELECT max(rowid) FROM moment_verdicts GROUP BY source_id, subject_sha256);
"""

# Line speakers (corpuslm.line_speakers): who spoke each line of a source whose recorder leaves
# lines unidentified (Bee's "Unknown"). `line_speakers` is derived state, the model's pick and
# confidence per line, rebuilt whole per source; `line_speaker_verdicts` are the owner's picks,
# append-only, keyed by (source, position), and always win over the model's.
LINE_SPEAKERS_TABLES = f"""CREATE TABLE IF NOT EXISTS line_speakers (
    {KNOWLEDGE_OBJECT_COLUMNS},
    source_id TEXT NOT NULL REFERENCES sources(id),
    position INTEGER NOT NULL CHECK (position >= 0),
    name TEXT NOT NULL CHECK (name <> ''),
    confidence REAL NOT NULL CHECK (confidence >= 0 AND confidence <= 1),
    build_key TEXT NOT NULL DEFAULT '',
    UNIQUE (source_id, position)
) STRICT;

CREATE TABLE IF NOT EXISTS line_speaker_verdicts (
    {KNOWLEDGE_OBJECT_COLUMNS},
    source_id TEXT NOT NULL REFERENCES sources(id),
    position INTEGER NOT NULL CHECK (position >= 0),
    name TEXT NOT NULL CHECK (name <> ''),
    source TEXT NOT NULL DEFAULT 'phone page' CHECK (source IN ('review file', 'phone page')),
    applied_at TEXT NOT NULL
) STRICT;

CREATE INDEX IF NOT EXISTS line_speaker_verdicts_slot
    ON line_speaker_verdicts (source_id, position);
"""

LINE_SPEAKERS_VIEW = """
CREATE VIEW IF NOT EXISTS vw_current_line_speaker_verdicts AS
SELECT * FROM line_speaker_verdicts
WHERE rowid IN (
    SELECT max(rowid) FROM line_speaker_verdicts GROUP BY source_id, position
);
"""

# Bodies of work (corpuslm.bodies): the references a monologue draws on, and the history of
# which were used. Master data: the owner names them and writes their note.
BODIES_TABLE = f"""CREATE TABLE IF NOT EXISTS bodies_of_work (
    {KNOWLEDGE_OBJECT_COLUMNS},
    name TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL CHECK (kind IN ('standing', 'occasional')),
    text_source_id TEXT REFERENCES sources(id),
    corpus_id TEXT REFERENCES corpora(id),
    source_id TEXT REFERENCES sources(id),
    note TEXT NOT NULL DEFAULT '',
    manuscript TEXT NOT NULL DEFAULT '',
    directory TEXT NOT NULL DEFAULT '',
    sheet_sha256 TEXT NOT NULL DEFAULT '',
    last_used_at TEXT NOT NULL DEFAULT '',
    CHECK ((text_source_id IS NOT NULL) + (corpus_id IS NOT NULL) + (source_id IS NOT NULL) = 1)
) STRICT;
"""

# Monologues (corpuslm.monologues): the first artifact. `monologues` is master data (the owner
# names one and writes its brief); its moments and bodies are lists; `monologue_runs` is the
# record of every recipe run, keyed by the ingredients hash so the same inputs never run twice.
MONOLOGUES_TABLES = f"""CREATE TABLE IF NOT EXISTS monologues (
    {KNOWLEDGE_OBJECT_COLUMNS},
    name TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL DEFAULT '',
    brief TEXT NOT NULL DEFAULT '',
    manuscript TEXT NOT NULL DEFAULT '',
    directory TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'recorded', 'archived'))
) STRICT;

CREATE TABLE IF NOT EXISTS monologue_moments (
    monologue_id TEXT NOT NULL REFERENCES monologues(id),
    source_id TEXT NOT NULL REFERENCES sources(id),
    subject_sha256 TEXT NOT NULL CHECK (length(subject_sha256) = 64),
    UNIQUE (monologue_id, source_id, subject_sha256)
) STRICT;

CREATE TABLE IF NOT EXISTS monologue_bodies (
    monologue_id TEXT NOT NULL REFERENCES monologues(id),
    body_id TEXT NOT NULL REFERENCES bodies_of_work(id),
    UNIQUE (monologue_id, body_id)
) STRICT;

CREATE TABLE IF NOT EXISTS monologue_runs (
    {KNOWLEDGE_OBJECT_COLUMNS},
    monologue_id TEXT NOT NULL REFERENCES monologues(id),
    number INTEGER NOT NULL CHECK (number >= 1),
    ingredients_sha256 TEXT NOT NULL CHECK (length(ingredients_sha256) = 64),
    ingredients TEXT NOT NULL CHECK (json_valid(ingredients)),
    recipe TEXT NOT NULL,
    recipe_sha256 TEXT NOT NULL,
    model TEXT NOT NULL,
    prior_run_id TEXT NOT NULL DEFAULT '',
    fresh INTEGER NOT NULL DEFAULT 0 CHECK (fresh IN (0, 1)),
    title TEXT NOT NULL DEFAULT '',
    prior TEXT NOT NULL DEFAULT '',
    output TEXT NOT NULL,
    tab TEXT NOT NULL DEFAULT '',
    tokens_in INTEGER NOT NULL DEFAULT 0,
    tokens_out INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0,
    UNIQUE (monologue_id, ingredients_sha256),
    UNIQUE (monologue_id, number)
) STRICT;
"""

SOURCES_TABLE = f"""CREATE TABLE IF NOT EXISTS sources (
    {KNOWLEDGE_OBJECT_COLUMNS},
    kind TEXT NOT NULL DEFAULT 'youtube'
        CHECK (kind IN ('youtube', 'bee', 'text', 'vimeo', 'file')),
    locator TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    channel_id TEXT NOT NULL DEFAULT '',
    channel_title TEXT NOT NULL DEFAULT '',
    published_at TEXT NOT NULL DEFAULT 'UNKNOWN',
    duration_seconds INTEGER CHECK (duration_seconds IS NULL OR duration_seconds >= 0),
    description TEXT NOT NULL DEFAULT '',
    thumbnail_url TEXT NOT NULL DEFAULT '',
    language TEXT NOT NULL DEFAULT '',
    caption_language TEXT NOT NULL DEFAULT '',
    caption_kind TEXT NOT NULL DEFAULT ''
        CHECK (caption_kind IN ('', 'manual', 'generated', 'none', 'unknown')),
    metadata_source TEXT NOT NULL DEFAULT ''
        CHECK (metadata_source IN ('', 'dataapi', 'oembed', 'vimeo', 'ffprobe')),
    has_caption_track INTEGER CHECK (has_caption_track IS NULL OR has_caption_track IN (0, 1)),
    status TEXT NOT NULL DEFAULT 'added'
        CHECK (status IN ('added', 'ingested', 'no_captions', 'unavailable', 'failed', 'ignored')),
    fetcher TEXT NOT NULL DEFAULT '',
    transcript_state TEXT NOT NULL DEFAULT ''
        CHECK (transcript_state IN ('', 'RAW', 'DETERMINISTIC-ONLY', 'LLM-CLEANED')),
    last_error TEXT NOT NULL DEFAULT '',
    perspective TEXT
) STRICT;
"""

TABLES = f"""
{SOURCES_TABLE}

CREATE TABLE IF NOT EXISTS source_tags (
    {KNOWLEDGE_OBJECT_COLUMNS},
    source_id TEXT NOT NULL REFERENCES sources(id),
    position INTEGER NOT NULL CHECK (position >= 0),
    tag TEXT NOT NULL,
    UNIQUE (source_id, position)
) STRICT;

CREATE TABLE IF NOT EXISTS source_topics (
    {KNOWLEDGE_OBJECT_COLUMNS},
    source_id TEXT NOT NULL REFERENCES sources(id),
    position INTEGER NOT NULL CHECK (position >= 0),
    topic TEXT NOT NULL,
    UNIQUE (source_id, position)
) STRICT;

CREATE TABLE IF NOT EXISTS source_people (
    {KNOWLEDGE_OBJECT_COLUMNS},
    source_id TEXT NOT NULL REFERENCES sources(id),
    position INTEGER NOT NULL CHECK (position >= 0),
    name TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT '',
    UNIQUE (source_id, position)
) STRICT;

CREATE TABLE IF NOT EXISTS source_feeds (
    {KNOWLEDGE_OBJECT_COLUMNS},
    source_id TEXT NOT NULL REFERENCES sources(id),
    position INTEGER NOT NULL CHECK (position >= 0),
    feed_id TEXT NOT NULL,
    UNIQUE (source_id, position)
) STRICT;

CREATE TABLE IF NOT EXISTS corpora (
    {KNOWLEDGE_OBJECT_COLUMNS},
    name TEXT NOT NULL UNIQUE,
    person TEXT NOT NULL DEFAULT '',
    subject TEXT NOT NULL DEFAULT '',
    auto_ingest INTEGER NOT NULL DEFAULT 0 CHECK (auto_ingest IN (0, 1)),
    llm_cleanup INTEGER NOT NULL DEFAULT 1 CHECK (llm_cleanup IN (0, 1))
) STRICT;

CREATE TABLE IF NOT EXISTS corpus_topics (
    {KNOWLEDGE_OBJECT_COLUMNS},
    corpus_id TEXT NOT NULL REFERENCES corpora(id),
    position INTEGER NOT NULL CHECK (position >= 0),
    topic TEXT NOT NULL,
    UNIQUE (corpus_id, position)
) STRICT;

CREATE TABLE IF NOT EXISTS corpus_perspectives (
    {KNOWLEDGE_OBJECT_COLUMNS},
    corpus_id TEXT NOT NULL REFERENCES corpora(id),
    position INTEGER NOT NULL CHECK (position >= 0),
    perspective TEXT NOT NULL,
    UNIQUE (corpus_id, position)
) STRICT;

CREATE TABLE IF NOT EXISTS corpus_members (
    {KNOWLEDGE_OBJECT_COLUMNS},
    corpus_id TEXT NOT NULL REFERENCES corpora(id),
    source_id TEXT NOT NULL REFERENCES sources(id),
    reason TEXT NOT NULL CHECK (reason IN ('author', 'discovered', 'consumer')),
    UNIQUE (corpus_id, source_id)
) STRICT;

CREATE TABLE IF NOT EXISTS fetch_attempts (
    {KNOWLEDGE_OBJECT_COLUMNS},
    source_id TEXT NOT NULL REFERENCES sources(id),
    fetcher TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('ok', 'skipped', 'none', 'error')),
    detail TEXT NOT NULL DEFAULT ''
) STRICT;

CREATE TABLE IF NOT EXISTS artifacts (
    {KNOWLEDGE_OBJECT_COLUMNS},
    source_id TEXT REFERENCES sources(id),
    corpus_id TEXT REFERENCES corpora(id),
    owner TEXT GENERATED ALWAYS AS (coalesce(source_id, corpus_id)) VIRTUAL,
    node TEXT NOT NULL,
    path TEXT NOT NULL DEFAULT '',
    sha256 TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'built'
        CHECK (state IN ('built', 'stale', 'failed', 'skipped')),
    inputs TEXT NOT NULL DEFAULT '{{}}' CHECK (json_valid(inputs)),
    provenance TEXT NOT NULL DEFAULT '{{}}' CHECK (json_valid(provenance)),
    CHECK ((source_id IS NULL) <> (corpus_id IS NULL)),
    UNIQUE (source_id, node),
    UNIQUE (corpus_id, node)
) STRICT;

CREATE TABLE IF NOT EXISTS review_verdicts (
    {KNOWLEDGE_OBJECT_COLUMNS},
    source_id TEXT NOT NULL REFERENCES sources(id),
    key TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('ambiguity', 'speaker')),
    verdict TEXT NOT NULL,
    span TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'review file' CHECK (source IN ('review file', 'phone page')),
    applied_at TEXT NOT NULL,
    subject_sha256 TEXT NOT NULL CHECK (length(subject_sha256) = 64),
    previous_subject_sha256 TEXT
        CHECK (previous_subject_sha256 IS NULL OR length(previous_subject_sha256) = 64)
) STRICT;

CREATE TABLE IF NOT EXISTS speaker_verdicts (
    {KNOWLEDGE_OBJECT_COLUMNS},
    source_id TEXT NOT NULL REFERENCES sources(id),
    role TEXT NOT NULL,
    name TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS corrections (
    {KNOWLEDGE_OBJECT_COLUMNS},
    span_norm TEXT NOT NULL CHECK (span_norm <> ''),
    verdict TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('term', 'reading')),
    origin_source TEXT NOT NULL REFERENCES sources(id),
    origin_key TEXT NOT NULL
) STRICT;

{REVIEW_ANSWERS_TABLE}
{MODEL_SUGGESTIONS_TABLES}
{FEEDS_TABLES}
{CLEANED_SEGMENTS_TABLES}
CREATE TABLE IF NOT EXISTS runs (
    {KNOWLEDGE_OBJECT_COLUMNS},
    scope TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'ok', 'error')),
    started_at TEXT NOT NULL,
    finished_at TEXT,
    sources INTEGER CHECK (sources IS NULL OR sources >= 0),
    failed_items INTEGER CHECK (failed_items IS NULL OR failed_items >= 0),
    detail TEXT NOT NULL DEFAULT '',
    CHECK ((status = 'running') = (finished_at IS NULL))
) STRICT;

CREATE TABLE IF NOT EXISTS change_log (
    {KNOWLEDGE_OBJECT_COLUMNS},
    table_name TEXT NOT NULL,
    row_id TEXT NOT NULL,
    column_name TEXT NOT NULL,
    old_value ANY,
    new_value ANY,
    row_version INTEGER
) STRICT;

CREATE TABLE IF NOT EXISTS locks (
    owner TEXT PRIMARY KEY NOT NULL,
    holder TEXT NOT NULL,
    acquired_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS segments (
    rowid INTEGER PRIMARY KEY,
    source_id TEXT NOT NULL REFERENCES sources(id),
    position INTEGER NOT NULL CHECK (position >= 0),
    start_seconds REAL NOT NULL CHECK (start_seconds >= 0),
    end_seconds REAL NOT NULL CHECK (end_seconds >= start_seconds),
    speaker TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL,
    language TEXT CHECK (language <> ''),
    UNIQUE (source_id, position)
) STRICT;

CREATE INDEX IF NOT EXISTS review_verdicts_slot ON review_verdicts (source_id, key);
CREATE INDEX IF NOT EXISTS speaker_verdicts_slot ON speaker_verdicts (source_id, role);
CREATE INDEX IF NOT EXISTS corrections_slot ON corrections (span_norm);
CREATE INDEX IF NOT EXISTS corpus_members_source ON corpus_members (source_id);
CREATE INDEX IF NOT EXISTS change_log_row ON change_log (table_name, row_id);

CREATE VIRTUAL TABLE IF NOT EXISTS segments_fts USING fts5(
    text, source_id UNINDEXED,
    content='segments', content_rowid='rowid',
    tokenize='unicode61'
);

{CLAIMS_TABLE}

{CONCEPTS_TABLES}

{MOMENTS_TABLES}

{BODIES_TABLE}

{MONOLOGUES_TABLES}

{LINE_SPEAKERS_TABLES}

{DIRECTIVES_TABLES}

{ENGLISH_SEGMENTS_TABLES}
"""

# Master data: every column whose change is written to change_log by trigger.
MASTER_COLUMNS: dict[str, tuple[str, ...]] = {
    "sources": (
        "kind", "locator", "title", "channel_id", "channel_title", "published_at",
        "duration_seconds",
        "description", "thumbnail_url", "language", "caption_language", "caption_kind",
        "metadata_source", "has_caption_track", "status", "fetcher", "transcript_state",
        "last_error", "perspective", "metadata",
    ),
    "corpora": ("name", "person", "subject", "auto_ingest", "llm_cleanup", "metadata"),
    "corpus_members": ("reason", "metadata"),
    "review_answers": ("verdict", "answered_at", "metadata"),
    "feeds": ("kind", "title", "last_scanned_at", "metadata"),
    "source_skips": ("feed_id", "title", "reason", "skipped_at", "lifted_at", "metadata"),
    "monologues": ("name", "title", "brief", "manuscript", "directory", "state", "metadata"),
    "bodies_of_work": (
        "name", "kind", "text_source_id", "corpus_id", "source_id", "note", "manuscript",
        "directory", "sheet_sha256", "last_used_at", "metadata",
    ),
}  # fmt: skip

# Lists of a master row, one row per element: (table, parent column, the
# list's name in change_log, the element column(s)).
LIST_TABLES: tuple[tuple[str, str, str, str], ...] = (
    ("source_tags", "source_id", "tags", "{r}.tag"),
    ("source_topics", "source_id", "topics", "{r}.topic"),
    ("source_people", "source_id", "people", "json_object('name', {r}.name, 'role', {r}.role)"),
    ("source_feeds", "source_id", "feeds", "{r}.feed_id"),
    ("corpus_topics", "corpus_id", "topic", "{r}.topic"),
    ("corpus_perspectives", "corpus_id", "perspective", "{r}.perspective"),
)

APPEND_ONLY = (
    "review_verdicts",
    "speaker_verdicts",
    "corrections",
    "fetch_attempts",
    "change_log",
    "concept_verdicts",
    "moment_verdicts",
    "line_speaker_verdicts",
    "directive_verdicts",
)


_LOG_COLUMNS = (
    "id, version, created_at, created_by, schema_version, metadata, "
    "table_name, row_id, column_name, old_value, new_value, row_version"
)


def _log_values(table: str, row_id: str, column: str, old: str, new: str, version: str) -> str:
    return (
        "'chg-' || lower(hex(randomblob(6))), 1, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), "
        f"'trigger', '{SCHEMA_VERSION}', '{{}}', '{table}', {row_id}, '{column}', "
        f"{old}, {new}, {version}"
    )


def _master_trigger(table: str, columns: tuple[str, ...]) -> str:
    body = "\n".join(
        f"    INSERT INTO change_log ({_LOG_COLUMNS})\n"
        "    SELECT "
        f"{_log_values(table, 'new.id', column, f'old.{column}', f'new.{column}', 'new.version')}"
        f"\n    WHERE old.{column} IS NOT new.{column};"
        for column in columns
    )
    return (
        f"CREATE TRIGGER IF NOT EXISTS {table}_change_log AFTER UPDATE ON {table} BEGIN\n"
        f"{body}\nEND;"
    )


def _append_only_trigger(table: str) -> str:
    """The two triggers that abort any UPDATE or DELETE on an append-only table."""
    return "\n".join(
        f"CREATE TRIGGER IF NOT EXISTS {table}_no_{event.lower()} BEFORE {event} "
        f"ON {table} BEGIN\n    SELECT RAISE(ABORT, '{table} is append-only: "
        f"write a new row instead of {event}');\nEND;"
        for event in ("UPDATE", "DELETE")
    )


def _triggers() -> str:
    out = [_master_trigger(table, columns) for table, columns in MASTER_COLUMNS.items()]
    for table, parent, name, element in LIST_TABLES:
        new_el = element.format(r="new")
        old_el = element.format(r="old")
        out.append(
            f"CREATE TRIGGER IF NOT EXISTS {table}_log_add AFTER INSERT ON {table} BEGIN\n"
            f"    INSERT INTO change_log ({_LOG_COLUMNS}) VALUES "
            f"({_log_values(table, f'new.{parent}', name, 'NULL', new_el, 'NULL')});\nEND;"
        )
        out.append(
            f"CREATE TRIGGER IF NOT EXISTS {table}_log_remove AFTER DELETE ON {table} BEGIN\n"
            f"    INSERT INTO change_log ({_LOG_COLUMNS}) VALUES "
            f"({_log_values(table, f'old.{parent}', name, old_el, 'NULL', 'NULL')});\nEND;"
        )
    for table in APPEND_ONLY:
        out.append(_append_only_trigger(table))
    out.append(
        """CREATE TRIGGER IF NOT EXISTS segments_ai AFTER INSERT ON segments BEGIN
    INSERT INTO segments_fts(rowid, text, source_id) VALUES (new.rowid, new.text, new.source_id);
END;
CREATE TRIGGER IF NOT EXISTS segments_ad AFTER DELETE ON segments BEGIN
    INSERT INTO segments_fts(segments_fts, rowid, text, source_id)
        VALUES ('delete', old.rowid, old.text, old.source_id);
END;
CREATE TRIGGER IF NOT EXISTS segments_au AFTER UPDATE ON segments BEGIN
    INSERT INTO segments_fts(segments_fts, rowid, text, source_id)
        VALUES ('delete', old.rowid, old.text, old.source_id);
    INSERT INTO segments_fts(rowid, text, source_id) VALUES (new.rowid, new.text, new.source_id);
END;"""
    )
    out.append(CLEANED_SEGMENTS_TRIGGERS)
    out.append(ENGLISH_SEGMENTS_TRIGGERS)
    return "\n".join(out)


VIEWS = (
    """
CREATE VIEW IF NOT EXISTS vw_corpus_members AS
SELECT m.id, m.corpus_id, m.source_id, m.reason, m.created_at,
       CASE v.status WHEN 'added' THEN 'queued' WHEN 'ingested' THEN 'ingested'
                     WHEN 'ignored' THEN 'ignored' ELSE 'failed' END AS member_status
FROM corpus_members m JOIN sources v ON v.id = m.source_id;

CREATE VIEW IF NOT EXISTS vw_search_segments AS
SELECT s.rowid AS segment_rowid, s.source_id, s.position, s.start_seconds, s.end_seconds,
       s.speaker, s.text, v.title
FROM segments s JOIN sources v ON v.id = s.source_id
WHERE v.status <> 'ignored';

CREATE VIEW IF NOT EXISTS vw_current_review_verdicts AS
SELECT * FROM review_verdicts
WHERE rowid IN (SELECT max(rowid) FROM review_verdicts GROUP BY source_id, key);

CREATE VIEW IF NOT EXISTS vw_current_speaker_verdicts AS
SELECT * FROM speaker_verdicts
WHERE rowid IN (SELECT max(rowid) FROM speaker_verdicts GROUP BY source_id, role);

CREATE VIEW IF NOT EXISTS vw_current_corrections AS
SELECT * FROM corrections
WHERE rowid IN (SELECT max(rowid) FROM corrections GROUP BY span_norm);
"""
    + CONCEPTS_VIEW
    + MOMENTS_VIEW
    + LINE_SPEAKERS_VIEW
    + DIRECTIVES_VIEW
)

TRIGGERS = _triggers()
SCHEMA = TABLES + "\n" + TRIGGERS + "\n" + VIEWS


class CorruptValue(ValueError):
    """A stored JSON value that does not parse: bad data is never read as a default."""


class NewerDatabase(RuntimeError):
    """The database was written by a newer corpuslm (its user_version is higher)."""


class MigrationFailed(RuntimeError):
    """A migration or its backup did not verify; the database is left as it was."""


def now_iso(now: datetime | None = None) -> str:
    """`now` (default: the clock) as the stamp every row carries."""
    return clock.iso(now or clock.utc_now())


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def standard_fields(
    prefix: str | None = None, *, id: str | None = None, created_by: str = "cli"
) -> dict[str, Any]:
    """Fresh KnowledgeObject base fields; the single constructor for every
    table. `created_by` is the client id (cli | podlm | authorlm | runner) (D16)."""
    if id is None:
        if prefix is None:
            raise ValueError("ko_fields needs a prefix or an id")
        id = new_id(prefix)
    return {
        "id": id,
        "version": 1,
        "created_at": now_iso(),
        "created_by": created_by,
        "schema_version": SCHEMA_VERSION,
        "metadata": json.dumps({"user": getpass.getuser()}),
    }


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


# ---- migrations -------------------------------------------------------------

# Columns the v1 schema gained after it first shipped; a v1 database made
# before them gets them before the v1 → v2 rebuild reads it.
V1_ADDED_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    "videos": (
        ("topics", "TEXT NOT NULL DEFAULT '[]'"),
        ("people", "TEXT NOT NULL DEFAULT '[]'"),
        ("perspective", "TEXT NOT NULL DEFAULT ''"),
    ),
}

V1_TABLES = (
    "videos", "corpora", "corpus_members", "fetch_attempts", "artifacts",
    "review_verdicts", "speaker_verdicts", "corrections", "locks", "segments",
)  # fmt: skip

# The tables whose rows are irreplaceable owner work; a backup must carry
# every one of their rows before a migration may start.
OWNER_TABLES = (
    "review_verdicts",
    "speaker_verdicts",
    "corrections",
    "review_answers",
    "concept_verdicts",
    "moment_verdicts",
    "line_speaker_verdicts",
    "directive_verdicts",
)


def _ko_copy(prefix: str, created_at: str = "p.created_at") -> str:
    return (
        f"'{prefix}-' || lower(hex(randomblob(6))), 1, {created_at}, 'migration', "
        f"'{SCHEMA_VERSION}', '{{}}'"
    )


STANDARD_COLUMNS = "id, version, created_at, created_by, schema_version, metadata"

# v1 → v2: STRICT tables with CHECK and FOREIGN KEY constraints, JSON lists
# into one row per element, segment columns renamed, membership status
# derived from the source's, decision tables append-only with a content hash.
# The v1 tables are renamed to legacy_v1_* first, read, then dropped.
V1_TO_V2_COPY = f"""
INSERT INTO sources ({STANDARD_COLUMNS}, kind, locator, title, channel_id, channel_title,
    published_at,
    duration_seconds, description, thumbnail_url, language, caption_language, caption_kind,
    metadata_source, has_caption_track, status, fetcher, transcript_state, last_error,
    perspective)
SELECT {STANDARD_COLUMNS}, 'youtube', url, title, channel_id, channel_title, published_at,
    duration_seconds, description, thumbnail_url, language, caption_language, caption_kind,
    metadata_source, has_caption_track, status, fetcher, transcript_state, last_error,
    nullif(perspective, '')
FROM legacy_v1_videos ORDER BY rowid;

INSERT INTO source_tags ({STANDARD_COLUMNS}, source_id, position, tag)
SELECT {_ko_copy("vtg")}, p.id, CAST(j.key AS INTEGER), j.value
FROM legacy_v1_videos p, json_each(p.tags) j ORDER BY p.rowid, j.key;

INSERT INTO source_topics ({STANDARD_COLUMNS}, source_id, position, topic)
SELECT {_ko_copy("vtp")}, p.id, CAST(j.key AS INTEGER), j.value
FROM legacy_v1_videos p, json_each(p.topics) j ORDER BY p.rowid, j.key;

INSERT INTO source_people ({STANDARD_COLUMNS}, source_id, position, name, role)
SELECT {_ko_copy("vpp")}, p.id, CAST(j.key AS INTEGER),
       json_extract(j.value, '$.name'), coalesce(json_extract(j.value, '$.role'), '')
FROM legacy_v1_videos p, json_each(p.people) j ORDER BY p.rowid, j.key;

INSERT INTO corpora ({STANDARD_COLUMNS}, name, person, subject, auto_ingest, llm_cleanup)
SELECT {STANDARD_COLUMNS}, name, person, subject, auto_ingest, llm_cleanup
FROM legacy_v1_corpora ORDER BY rowid;

INSERT INTO corpus_topics ({STANDARD_COLUMNS}, corpus_id, position, topic)
SELECT {_ko_copy("ctp")}, p.id, CAST(j.key AS INTEGER), j.value
FROM legacy_v1_corpora p, json_each(p.topic) j ORDER BY p.rowid, j.key;

INSERT INTO corpus_perspectives ({STANDARD_COLUMNS}, corpus_id, position, perspective)
SELECT {_ko_copy("cps")}, p.id, CAST(j.key AS INTEGER), j.value
FROM legacy_v1_corpora p, json_each(p.perspective) j ORDER BY p.rowid, j.key;

INSERT INTO corpus_members ({STANDARD_COLUMNS}, corpus_id, source_id, reason)
SELECT {STANDARD_COLUMNS}, corpus_id, video_id, reason FROM legacy_v1_corpus_members ORDER BY rowid;

INSERT INTO fetch_attempts ({STANDARD_COLUMNS}, source_id, fetcher, outcome, detail)
SELECT {STANDARD_COLUMNS}, video_id, fetcher, outcome, detail
FROM legacy_v1_fetch_attempts ORDER BY rowid;

INSERT INTO artifacts ({STANDARD_COLUMNS}, source_id, corpus_id, node, path, sha256, state,
    inputs, provenance)
SELECT {STANDARD_COLUMNS},
       CASE WHEN owner IN (SELECT id FROM sources) THEN owner END,
       CASE WHEN owner IN (SELECT id FROM corpora) THEN owner END,
       node, path, sha256, state, inputs, provenance
FROM legacy_v1_artifacts ORDER BY rowid;

INSERT INTO review_verdicts ({STANDARD_COLUMNS}, source_id, key, kind, verdict, span, role, source,
    applied_at, subject_sha256, previous_subject_sha256)
SELECT {STANDARD_COLUMNS}, video_id, key, kind, verdict, span, role, source,
       CASE WHEN applied_at = '' THEN created_at ELSE applied_at END,
       corpuslm_subject_sha256(kind, video_id, span, role), NULL
FROM legacy_v1_review_verdicts ORDER BY rowid;

INSERT INTO speaker_verdicts ({STANDARD_COLUMNS}, source_id, role, name)
SELECT {STANDARD_COLUMNS}, video_id, role, name FROM legacy_v1_speaker_verdicts ORDER BY rowid;

INSERT INTO corrections ({STANDARD_COLUMNS}, span_norm, verdict, kind, origin_source, origin_key)
SELECT {STANDARD_COLUMNS}, span_norm, verdict, kind, origin_video, origin_key
FROM legacy_v1_corrections ORDER BY rowid;

INSERT INTO locks (owner, holder, acquired_at, expires_at)
SELECT owner, holder, acquired_at, expires_at FROM legacy_v1_locks;

INSERT INTO segments (rowid, source_id, position, start_seconds, end_seconds, speaker, text)
SELECT rowid, video_id, idx, t0, t1, speaker, text FROM legacy_v1_segments ORDER BY rowid;
"""


# v2 -> v3 added the playlist/channel list under its first names; v3 -> v4 renames it. A v2
# database is brought to v3 first so one script handles both.
V2_TO_V3_TABLE = """
CREATE TABLE IF NOT EXISTS video_sources (
    id TEXT PRIMARY KEY NOT NULL, version INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL,
    created_by TEXT NOT NULL, schema_version TEXT NOT NULL,
    metadata TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(metadata)),
    video_id TEXT NOT NULL REFERENCES videos(id),
    position INTEGER NOT NULL CHECK (position >= 0),
    source_id TEXT NOT NULL,
    UNIQUE (video_id, position)
) STRICT;
"""

# v3 -> v4: `videos` becomes `sources` (a YouTube video or a Bee conversation) with a `kind`;
# `url` becomes `locator`; every `video_id` becomes `source_id`; the playlist/channel list
# becomes `source_feeds`; the corpus-level list is dropped (a corpus records no feed). Triggers
# and views are dropped and rebuilt from SCHEMA because their text names tables.
V3_TO_V4_RENAMES = [
    "ALTER TABLE video_sources RENAME COLUMN source_id TO feed_id;",
    "ALTER TABLE videos RENAME TO sources;",
    "ALTER TABLE sources RENAME COLUMN url TO locator;",
    "ALTER TABLE sources ADD COLUMN kind TEXT NOT NULL DEFAULT 'youtube' "
    "CHECK (kind IN ('youtube', 'bee'));",
    "ALTER TABLE video_tags RENAME TO source_tags;",
    "ALTER TABLE video_topics RENAME TO source_topics;",
    "ALTER TABLE video_people RENAME TO source_people;",
    "ALTER TABLE video_sources RENAME TO source_feeds;",
    *(
        f"ALTER TABLE {table} RENAME COLUMN video_id TO source_id;"
        for table in (
            "source_tags", "source_topics", "source_people", "source_feeds", "corpus_members",
            "fetch_attempts", "artifacts", "review_verdicts", "speaker_verdicts", "segments",
        )
    ),
    "ALTER TABLE corrections RENAME COLUMN origin_video TO origin_source;",
    "ALTER TABLE runs RENAME COLUMN videos TO sources;",
    "DROP INDEX IF EXISTS corpus_members_video;",
]  # fmt: skip


def _v3_to_v4_script(connection: sqlite3.Connection) -> list[str]:
    drops = [
        f"DROP TRIGGER IF EXISTS {name};"
        for (name,) in connection.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")
    ]
    drops += [
        f"DROP VIEW IF EXISTS {name};"
        for (name,) in connection.execute("SELECT name FROM sqlite_master WHERE type = 'view'")
    ]
    drops += ["DROP TABLE IF EXISTS segments_fts;"]
    tail = ["DROP TABLE IF EXISTS corpus_sources;"]
    rebuild = ["INSERT INTO segments_fts(segments_fts) VALUES ('rebuild');"]
    return [*drops, *V3_TO_V4_RENAMES, *tail, *_statements(SCHEMA), *rebuild]


def _v4_to_v5_script() -> list[str]:
    """Additive: the review answers table and its change-log trigger."""
    return [
        *_statements(REVIEW_ANSWERS_TABLE),
        _master_trigger("review_answers", MASTER_COLUMNS["review_answers"]),
    ]


def _v5_to_v6_script() -> list[str]:
    """Additive: the model suggestions table and its candidates table."""
    return _statements(MODEL_SUGGESTIONS_TABLES)


def _v6_to_v7_script() -> list[str]:
    """Additive: the tracked feeds table and the skipped sources table, each with its
    change-log trigger."""
    return [
        *_statements(FEEDS_TABLES),
        _master_trigger("feeds", MASTER_COLUMNS["feeds"]),
        _master_trigger("source_skips", MASTER_COLUMNS["source_skips"]),
    ]


def _v7_to_v8_script() -> list[str]:
    """Additive: the cleaned segments table, its full-text index and its triggers (both empty;
    `beelm corpus index` fills them from the transcripts already built)."""
    return [*_statements(CLEANED_SEGMENTS_TABLES), *_statements(CLEANED_SEGMENTS_TRIGGERS)]


def _v9_to_v10_script() -> list[str]:
    """Additive: the claims table and its index (empty; `corpuslm claims build` and
    `corpuslm claims import-digests` fill it)."""
    return _statements(CLAIMS_TABLE)


def _v8_to_v9_script(connection: sqlite3.Connection) -> list[str]:
    """Rebuild `sources` so its `status` CHECK allows `ignored`."""
    return _rebuild_sources_script(connection, "sources_v9")


def _v16_to_v17_script(connection: sqlite3.Connection) -> list[str]:
    """Rebuild `sources` so its `kind` CHECK allows `vimeo` and `file` and its `metadata_source`
    CHECK allows `vimeo` and `ffprobe` (ytlm's Vimeo and file sources, nagarkar/corpuslm#84)."""
    return _rebuild_sources_script(connection, "sources_v17")


def _v17_to_v18_script(connection: sqlite3.Connection) -> list[str]:
    """nagarkar/corpuslm#86: `claims` is rebuilt from `CLAIMS_TABLE` so its `kind` CHECK allows
    `directive` and it carries the nullable `addressee` and `heard` columns (every existing row
    keeps its values and NULL in both new columns); the directive verdict table appears empty
    with its view and append-only trigger (the rebuild re-creates every view and trigger from
    SCHEMA, so they come with it)."""
    return [
        *_statements(DIRECTIVES_TABLES),
        *_rebuild_table_script(connection, "claims", CLAIMS_TABLE, "claims_v18"),
    ]


def _v18_to_v19_script(connection: sqlite3.Connection) -> list[str]:
    """Additive (nagarkar/corpuslm#164): `segments.language` (NULL on every existing row: nobody
    recorded it) and the English transcript table, its full-text index and triggers (empty)."""
    have = {row[1] for row in connection.execute("PRAGMA table_info(segments)")}
    return [
        *(
            []
            if "language" in have
            else ["ALTER TABLE segments ADD COLUMN language TEXT CHECK (language <> '');"]
        ),
        *_statements(ENGLISH_SEGMENTS_TABLES),
        *_statements(ENGLISH_SEGMENTS_TRIGGERS),
    ]


def _v15_to_v16_script() -> list[str]:
    """Additive: the line-speaker tables (empty), their view and the append-only trigger of
    `line_speaker_verdicts` (`corpuslm speakers attribute` and the review page fill them)."""
    return [
        *_statements(LINE_SPEAKERS_TABLES),
        *_statements(LINE_SPEAKERS_VIEW),
        *_statements(_append_only_trigger("line_speaker_verdicts")),
    ]


def _v14_to_v15_script() -> list[str]:
    """Additive: the monologue tables (empty) and the change-log trigger of `monologues`."""
    return [
        *_statements(MONOLOGUES_TABLES),
        _master_trigger("monologues", MASTER_COLUMNS["monologues"]),
    ]


def _v13_to_v14_script() -> list[str]:
    """Additive: the bodies-of-work table (empty) and its change-log trigger."""
    return [
        *_statements(BODIES_TABLE),
        _master_trigger("bodies_of_work", MASTER_COLUMNS["bodies_of_work"]),
    ]


def _v12_to_v13_script() -> list[str]:
    """Additive: the moment tables, their view and the append-only trigger of `moment_verdicts`
    (all empty; `corpuslm moments import` and `corpuslm moments propose` fill them)."""
    return [
        *_statements(MOMENTS_TABLES),
        *_statements(MOMENTS_VIEW),
        *_statements(_append_only_trigger("moment_verdicts")),
    ]


def _v11_to_v12_script() -> list[str]:
    """Additive: the concept tables, their view and the append-only trigger of
    `concept_verdicts` (all empty; `corpuslm concepts build` fills them)."""
    return [
        *_statements(CONCEPTS_TABLES),
        *_statements(CONCEPTS_VIEW),
        *_statements(_append_only_trigger("concept_verdicts")),
    ]


def _v10_to_v11_script(connection: sqlite3.Connection) -> list[str]:
    """Rebuild `sources` so its `kind` CHECK allows `text` (corpuslm.text_source)."""
    return _rebuild_sources_script(connection, "sources_v11")


def _rebuild_sources_script(connection: sqlite3.Connection, scratch_name: str) -> list[str]:
    return _rebuild_table_script(connection, "sources", SOURCES_TABLE, scratch_name)


def _rebuild_table_script(
    connection: sqlite3.Connection, table: str, create_sql: str, scratch_name: str
) -> list[str]:
    """Rebuild `table` from its CREATE statement (a CHECK cannot be altered in place): a new
    table under `scratch_name`, every row copied by the column names the old table has (a column
    the new table adds reads NULL or its default), the old table dropped, the new one renamed.
    Triggers and views are dropped first and rebuilt from SCHEMA, because SQLite refuses to
    rename while a trigger or view names a table that is gone. The caller runs this inside one
    transaction with foreign keys off and checks `foreign_key_check` before COMMIT. A table an
    earlier step of the same transaction creates is not there yet when the script is built: it
    is created from SCHEMA in its new shape, so nothing is rebuilt."""
    if table not in _tables(connection):
        return _statements(create_sql)
    drops = [
        f"DROP TRIGGER IF EXISTS {name};"
        for (name,) in connection.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")
    ]
    drops += [
        f"DROP VIEW IF EXISTS {name};"
        for (name,) in connection.execute("SELECT name FROM sqlite_master WHERE type = 'view'")
    ]
    create_sql = create_sql.strip()
    made = create_sql.replace(
        f"CREATE TABLE IF NOT EXISTS {table} (", f"CREATE TABLE {scratch_name} (", 1
    )
    made = made[: made.index(") STRICT;") + len(") STRICT;")]
    scratch = sqlite3.connect(":memory:")
    try:
        scratch.execute(made)
        new_columns = [row[1] for row in scratch.execute(f"PRAGMA table_info({scratch_name})")]
    finally:
        scratch.close()
    old_columns = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
    columns = ", ".join(column for column in new_columns if column in old_columns)
    return [
        *drops,
        made,
        f"INSERT INTO {scratch_name} ({columns}) SELECT {columns} FROM {table} ORDER BY rowid;",
        f"DROP TABLE {table};",
        f"ALTER TABLE {scratch_name} RENAME TO {table};",
        *_statements(SCHEMA),
    ]


def _user_version(connection: sqlite3.Connection) -> int:
    return connection.execute("PRAGMA user_version").fetchone()[0]


def _tables(connection: sqlite3.Connection) -> set[str]:
    return {
        row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }


def _counts(connection: sqlite3.Connection, tables) -> dict[str, int]:
    have = _tables(connection)
    return {
        table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in tables
        if table in have
    }


def backup(
    connection: sqlite3.Connection, db_path: Path, *, label: str, now: datetime | None = None
) -> Path:
    """A verified copy of the database under `<workspace>/backups/`, named
    with a UTC timestamp: written through SQLite's backup API to a temp
    file, checked with PRAGMA integrity_check and a row count of every
    owner table, then renamed into place. Raises MigrationFailed when the
    copy does not verify (the partial file is removed)."""
    directory = Path(db_path).parent / BACKUPS_DIRNAME
    directory.mkdir(exist_ok=True)
    stamp = (now or clock.utc_now()).astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    target = directory / f"{Path(db_path).stem}-{stamp}-{label}.sqlite"
    attempt = 1
    while target.exists():
        attempt += 1
        target = directory / f"{Path(db_path).stem}-{stamp}-{label}-{attempt}.sqlite"
    partial = target.with_name(target.name + ".partial")
    backup_connection = sqlite3.connect(str(partial))
    try:
        connection.backup(backup_connection)
        check = backup_connection.execute("PRAGMA integrity_check").fetchone()[0]
        want = _counts(connection, OWNER_TABLES)
        got = _counts(backup_connection, OWNER_TABLES)
    finally:
        backup_connection.close()
    if check != "ok" or want != got:
        partial.unlink(missing_ok=True)
        raise MigrationFailed(
            f"backup of {db_path} did not verify (integrity_check: {check}; "
            f"owner rows {want} vs copy {got}); nothing was migrated"
        )
    os.replace(partial, target)
    return target


def _backup_pattern(stem: str) -> re.Pattern[str]:
    """The names `backup` gives: `<stem>-<YYYYMMDDTHHMMSSZ>-<label>[-<n>].sqlite`."""
    return re.compile(rf"^{re.escape(stem)}-(\d{{8}}T\d{{6}}Z)-(.+?)(?:-(\d+))?\.sqlite$")


def prune_backups(db_path: Path, *, keep: int = BACKUPS_KEPT) -> list[str]:
    """Delete all but the `keep` newest backups of `db_path` that match the
    backup name pattern; return the names deleted, oldest first. Newest is
    by the UTC stamp in the name, then the `-n` suffix."""
    directory = Path(db_path).parent / BACKUPS_DIRNAME
    if not directory.is_dir():
        return []
    pattern = _backup_pattern(Path(db_path).stem)
    ours = []
    for path in directory.iterdir():
        match = pattern.match(path.name)
        if match and path.is_file():
            ours.append(((match.group(1), int(match.group(3) or 1)), path))
    ours.sort()
    doomed = [path for _, path in ours[: max(0, len(ours) - keep)]]
    for path in doomed:
        path.unlink()
    return [path.name for path in doomed]


def _subject_sha256(kind: str, source_id: str, span: str, role: str) -> str:
    from .identity import subject_sha256

    return subject_sha256(kind=kind, source_id=source_id, span=span, role=role)


def _run_in_transaction(
    connection: sqlite3.Connection, build, *, from_version: int, to_version: int
) -> bool:
    """Run the statements `build(conn)` returns in one explicit transaction,
    check foreign keys before COMMIT, and set user_version inside the same
    transaction. False when the database is no longer at `from_version`
    once the write lock is held (another process migrated it first)."""
    previous = connection.isolation_level
    connection.isolation_level = None  # explicit BEGIN/COMMIT below, nothing implicit
    try:
        # A rebuild renames tables; SQLite asks for foreign keys off meanwhile.
        connection.execute("PRAGMA foreign_keys=OFF")
        connection.execute("BEGIN IMMEDIATE")
        try:
            if _user_version(connection) != from_version:
                connection.execute("ROLLBACK")
                return False
            for statement in build(connection):
                connection.execute(statement)
            broken = connection.execute("PRAGMA foreign_key_check").fetchall()
            if broken:
                raise MigrationFailed(
                    f"foreign key check failed: {[tuple(row) for row in broken][:5]}"
                )
            connection.execute(f"PRAGMA user_version = {int(to_version)}")
            connection.execute("COMMIT")
            return True
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
    finally:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.isolation_level = previous


def _statements(script: str) -> list[str]:
    """Split a script into complete statements (trigger bodies included)."""
    out, buffer = [], ""
    for line in script.splitlines(keepends=True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            if buffer.strip():
                out.append(buffer.strip())
            buffer = ""
    if buffer.strip():
        raise MigrationFailed(f"incomplete SQL statement in migration: {buffer.strip()[:80]!r}")
    return out


def _v1_to_v2_script(connection: sqlite3.Connection) -> str:
    present = [table for table in V1_TABLES if table in _tables(connection)]
    drops = [
        "DROP TRIGGER IF EXISTS segments_ai;",
        "DROP TRIGGER IF EXISTS segments_ad;",
        "DROP TRIGGER IF EXISTS segments_au;",
        "DROP TABLE IF EXISTS segments_fts;",
    ]
    renames = [f"ALTER TABLE {table} RENAME TO legacy_v1_{table};" for table in present]
    # A v1 table that never existed has no rows to copy.
    absent = [f"legacy_v1_{table} " for table in V1_TABLES if table not in present]
    copies = [
        statement
        for statement in _statements(V1_TO_V2_COPY)
        if not any(absent_table in statement + " " for absent_table in absent)
    ]
    return "\n".join(
        [
            *drops,
            *renames,
            TABLES,
            *copies,
            *(f"DROP TABLE legacy_v1_{table};" for table in present),
            "INSERT INTO segments_fts(segments_fts) VALUES ('rebuild');",
            TRIGGERS,
            VIEWS,
        ]
    )


def _complete_v1(connection: sqlite3.Connection) -> None:
    """Bring a v1 database to the last v1 shape (the columns added after
    v1 first shipped), so the v2 copy can read every column."""
    for table, columns in V1_ADDED_COLUMNS.items():
        if table not in _tables(connection):
            continue
        have = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
        for name, declaration in columns:
            if name not in have:
                connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")


def migrate(connection: sqlite3.Connection, db_path: Path) -> dict:
    """Bring the database at `db_path` to USER_VERSION. A new, empty file
    gets the schema; a v1 database is backed up (verified) and rebuilt in
    one transaction, then checked with PRAGMA integrity_check. A newer
    database is declined. Returns what was done."""
    version = _user_version(connection)
    if version > USER_VERSION:
        raise NewerDatabase(
            f"{db_path} has schema version {version}; this corpuslm reads up to "
            f"{USER_VERSION}. Upgrade corpuslm; the database was not touched."
        )
    if version == USER_VERSION:
        return {"from": version, "to": version, "backup": None}
    if not ({"videos", "sources"} & _tables(connection)):
        _run_in_transaction(
            connection,
            lambda column: _statements(SCHEMA),
            from_version=version,
            to_version=USER_VERSION,
        )
        return {"from": version, "to": USER_VERSION, "backup": None, "created": True}
    saved = backup(connection, db_path, label=f"before-v{USER_VERSION}")
    deleted = prune_backups(db_path)  # only after the new one verified
    if version in (4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18):
        # From v8 on, every step checks every table's row count (the v8 -> v9, v10 -> v11 and
        # v16 -> v17 steps rebuild `sources`, the v17 -> v18 step rebuilds `claims`; the
        # additive steps may change nothing else).
        watched = (
            sorted(table for table in _tables(connection) if not table.startswith("sqlite_"))
            if version >= 8
            else OWNER_TABLES
        )
        before = _counts(connection, watched)

        def additive(column: sqlite3.Connection) -> list[str]:
            return [
                *(_v4_to_v5_script() if version == 4 else []),
                *(_v5_to_v6_script() if version <= 5 else []),
                *(_v6_to_v7_script() if version <= 6 else []),
                *(_v7_to_v8_script() if version <= 7 else []),
                *(_v8_to_v9_script(column) if version <= 8 else []),
                *(_v9_to_v10_script() if version <= 9 else []),
                *(_v10_to_v11_script(column) if version <= 10 else []),
                *(_v11_to_v12_script() if version <= 11 else []),
                *(_v12_to_v13_script() if version <= 12 else []),
                *(_v13_to_v14_script() if version <= 13 else []),
                *(_v14_to_v15_script() if version <= 14 else []),
                *(_v15_to_v16_script() if version <= 15 else []),
                *(_v16_to_v17_script(column) if version <= 16 else []),
                *(_v17_to_v18_script(column) if version <= 17 else []),
                *_v18_to_v19_script(column),
            ]

        if not _run_in_transaction(
            connection, additive, from_version=version, to_version=USER_VERSION
        ):
            return {
                "from": version,
                "to": USER_VERSION,
                "backup": str(saved),
                "backups_deleted": deleted,
                "by": "another process",
            }
        check = connection.execute("PRAGMA integrity_check").fetchone()[0]
        after = _counts(connection, watched)
        if check != "ok" or any(before[table] != after[table] for table in before):
            raise MigrationFailed(
                f"{db_path} after migration: integrity_check {check}; owner rows {before} -> "
                f"{after}. The verified backup is {saved}."
            )
        return {
            "from": version,
            "to": USER_VERSION,
            "backup": str(saved),
            "backups_deleted": deleted,
        }
    if version in (2, 3):
        dropped = (
            [
                row[0]
                for row in connection.execute("SELECT source_id FROM corpus_sources ORDER BY rowid")
            ]
            if "corpus_sources" in _tables(connection)
            else []
        )
        before = _counts(connection, OWNER_TABLES)

        def to_v4(column: sqlite3.Connection) -> list[str]:
            return [
                *(_statements(V2_TO_V3_TABLE) if version == 2 else []),
                *_v3_to_v4_script(column),
                *_v18_to_v19_script(column),
            ]

        if not _run_in_transaction(
            connection, to_v4, from_version=version, to_version=USER_VERSION
        ):
            return {
                "from": version,
                "to": USER_VERSION,
                "backup": str(saved),
                "by": "another process",
            }
        check = connection.execute("PRAGMA integrity_check").fetchone()[0]
        after = _counts(connection, OWNER_TABLES)
        if check != "ok" or any(before[table] != after[table] for table in before):
            raise MigrationFailed(
                f"{db_path} after migration: integrity_check {check}; owner rows {before} -> "
                f"{after}. The verified backup is {saved}."
            )
        return {
            "from": version,
            "to": USER_VERSION,
            "backup": str(saved),
            "backups_deleted": deleted,
            "dropped_corpus_feeds": dropped,
        }
    connection.create_function("corpuslm_subject_sha256", 4, _subject_sha256, deterministic=True)
    before = _counts(connection, OWNER_TABLES)

    def v1_to_v2(column: sqlite3.Connection) -> list[str]:
        _complete_v1(column)
        return _statements(_v1_to_v2_script(column))

    if not _run_in_transaction(connection, v1_to_v2, from_version=version, to_version=USER_VERSION):
        return {
            "from": version,
            "to": USER_VERSION,
            "backup": str(saved),
            "backups_deleted": deleted,
            "by": "another process",
        }
    check = connection.execute("PRAGMA integrity_check").fetchone()[0]
    after = _counts(connection, OWNER_TABLES)
    if check != "ok" or any(before[table] != after[table] for table in before):
        raise MigrationFailed(
            f"{db_path} after migration: integrity_check {check}; owner rows {before} → "
            f"{after}. The verified backup is {saved}."
        )
    return {"from": version, "to": USER_VERSION, "backup": str(saved), "backups_deleted": deleted}


class Database:
    def __init__(self, path: Path):
        self.path = path
        self.conn = sqlite3.connect(str(path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.migration = migrate(self.conn, Path(path))
        self.conn.execute("PRAGMA foreign_keys=ON")
        self._transaction_depth = 0

    def insert(self, table: str, row: dict[str, Any]) -> str:
        columns = ", ".join(row)
        placeholders = ", ".join("?" for _ in row)
        self.conn.execute(
            f"INSERT INTO {table} ({columns}) VALUES ({placeholders})", list(row.values())
        )
        self._maybe_commit()
        return row.get("id", "")

    def update(self, table: str, obj_id: str, changes: dict[str, Any]) -> None:
        """Evolve a mutable knowledge object, bumping its version."""
        sets = ", ".join(f"{column} = ?" for column in changes)
        self.conn.execute(
            f"UPDATE {table} SET {sets}, version = version + 1 WHERE id = ?",
            [*changes.values(), obj_id],
        )
        self._maybe_commit()

    def execute(self, sql: str, args: tuple | list = ()) -> sqlite3.Cursor:
        cursor = self.conn.execute(sql, args)
        self._maybe_commit()
        return cursor

    def one(self, sql: str, args: tuple | list = ()) -> sqlite3.Row | None:
        return self.conn.execute(sql, args).fetchone()

    def all(self, sql: str, args: tuple | list = ()) -> list[sqlite3.Row]:
        return self.conn.execute(sql, args).fetchall()

    def _maybe_commit(self) -> None:
        if not self._transaction_depth:
            self.conn.commit()

    @contextmanager
    def transaction(self):
        outermost = self._transaction_depth == 0
        if outermost:
            self.conn.execute("BEGIN IMMEDIATE")
        self._transaction_depth += 1
        try:
            yield
        except BaseException:
            self._transaction_depth -= 1
            if outermost:
                self.conn.rollback()
            raise
        else:
            self._transaction_depth -= 1
            if outermost:
                self.conn.commit()

    def close(self) -> None:
        self.conn.close()


def _count(connection: sqlite3.Connection, table: str) -> int:
    return connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]


def inspect(db_path: Path) -> dict:
    """Read-only facts about an existing database file, for `corpuslm doctor`:
    its user_version, journal mode, PRAGMA integrity_check, and a row count
    of every table. Opens it read-only and never creates, migrates or
    writes it; the caller checks that the file exists first (a `mode=ro`
    URI of a missing file is not an error everywhere)."""
    connection = sqlite3.connect(f"{Path(db_path).resolve().as_uri()}?mode=ro", uri=True)
    try:
        tables = [
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name NOT LIKE 'sqlite_%' AND name NOT LIKE 'segments_fts_%' "
                "AND name NOT LIKE 'cleaned_segments_fts_%' ORDER BY name"
            )
        ]
        return {
            "user_version": connection.execute("PRAGMA user_version").fetchone()[0],
            "journal_mode": connection.execute("PRAGMA journal_mode").fetchone()[0],
            "integrity_check": connection.execute("PRAGMA integrity_check").fetchone()[0],
            "tables": {table: _count(connection, table) for table in tables},
        }
    finally:
        connection.close()

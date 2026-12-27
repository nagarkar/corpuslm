# Storage schema

Status: DRAFT — not yet ratified by the owner. Written in ytlm on 2026-10-03
(nagarkar/ytlm#23) and moved here with the schema on 2026-10-03
(nagarkar/ytlm#50). Names like `pipeline-and-surfaces.md`, "(was D10)" and
the `#23` issue numbers refer to ytlm's docs and tracker.

Scope: the tables, views and history rules of the shared transcript
database, and how an older database is upgraded. Today the file is
ytlm's `<workspace>/ytlm.sqlite`; it moves to
`/Volumes/Crucial X6/corpuslm/transcript.sqlite` in a later step of
nagarkar/ytlm#50. The JSON state files beside it stay in each consumer's
docs (ytlm: `docs/design/storage-schema.md`). The storage decision itself
(hybrid SQLite catalog + FTS5 + artifact files, the KnowledgeObject base)
is in ytlm's `docs/design/pipeline-and-surfaces.md` and is unchanged.
This document mirrors the code: the schema is defined in
[`src/corpuslm/db.py`](../../src/corpuslm/db.py#L60) (`TABLES`, `TRIGGERS`, `VIEWS`)
and `tests/test_db.py::test_the_schema_document_mirrors_the_code` fails
when the two differ. Change the code first, this document with it.

What hangs off a source:

```mermaid
erDiagram
  sources ||--o{ source_tags : "tags"
  sources ||--o{ source_topics : "topics"
  sources ||--o{ source_people : "people"
  sources ||--o{ source_feeds : "feeds"
  feeds ||--o{ source_skips : "skipped through"
  sources ||--o{ fetch_attempts : "attempts"
  sources ||--o{ artifacts : "artifacts"
  sources ||--o{ review_verdicts : "verdicts"
  sources ||--o{ speaker_verdicts : "names"
  sources ||--o{ corrections : "origin of"
  sources ||--o{ segments : "indexed segments"
  sources ||--o{ model_suggestions : "model's suggestions"
  model_suggestions ||--o{ model_suggestion_candidates : "candidates"
```

What hangs off a corpus, and where the two meet:

```mermaid
erDiagram
  corpora ||--o{ corpus_topics : "topic"
  corpora ||--o{ corpus_perspectives : "perspective"
  corpora ||--o{ corpus_members : "members"
  sources ||--o{ corpus_members : "member of"
  corpora ||--o{ artifacts : "corpus note"
  corpora ||--o{ review_answers : "answers not yet landed"
  sources ||--o{ artifacts : "artifacts"
```

## One module owns the store (2026-10-03)

[`src/corpuslm/store.py`](../../src/corpuslm/store.py#L43) is the Repository: every
read and write of the database goes through a named method of `Store`
(`video`, `record_artifact`, `append_review_verdict`, `search` ...).
`db.py` holds the connection, the schema and the migrations. No other
module, here or in a consumer, writes SQL against this database;
`tests/test_db.py` fails when one in corpuslm does, and each consumer
keeps the same test over its own source. In ytlm, `document.py` reads
corpora and members and writes a corpus's `metadata` through
`Store.corpus_by_name`, `Store.ingested_member_rows` and
`Store.set_corpus_metadata` (2026-10-03); its one module allowed by name
is `adapters/_authorlm_real.py`, which speaks to authorlm's database
through authorlm's own handle, never to this one.

**Why:** architecture.md, "OOAD patterns": one module owns reads and
writes of a store, so the rules below (append-only decisions, derived
status, list tables) hold in one place.
**Rules out:** SQL in api.py, runner.py, review.py, reviewpage.py or
digest.py; a second module that knows the table layout.

## Integrity lives in the database (2026-10-03)

Every table is `STRICT`. Every enumerated column has a `CHECK` listing its
values; every reference has a `FOREIGN KEY` (`PRAGMA foreign_keys = ON` on
every connection); JSON columns carry `CHECK (json_valid(...))`. A stored
JSON value that does not parse raises `CorruptValue` naming it
(`db.loads`); it is never read as an empty default.

**Why:** architecture.md, "Relational design" and coding.md, "Failure": a
typo or a bad write stops where it is made, not discovered later.
**Rules out:** enums kept only in comments; reading a corrupt column as
"no topics".

## Lists are rows, not JSON (2026-10-03)

A video's tags, topics and people and a corpus's topic, perspective and
sources were JSON lists in one column; each is now a table with one row
per element and its `position` (third normal form). The Repository reads
them back as Python lists under the old names, so callers see
`video["tags"]` as before. JSON objects that are read and written whole
and never joined on stay JSON documents: `metadata`, `artifacts.inputs`,
`artifacts.provenance`.

**Why:** architecture.md, "Relational design": normalize to 3NF; no query
profile was measured that would justify keeping the lists denormalized.
**Rules out:** new JSON-list columns.

## Explicit names; JSON artifacts keep theirs (2026-10-03)

The segment columns are `position`, `start_seconds` and `end_seconds`
(they were `idx`, `t0`, `t1`). Only the database columns changed:
`transcript.json`, the digest and every other JSON artifact keep `idx`,
`t0` and `t1`, which their schemas under ytlm's `src/ytlm/schemas/` define, and
`Store.replace_segments` maps one to the other.

**Why:** architecture.md, "Relational design": explicit names, no
abbreviations.
**Rules out:** renaming fields in JSON artifacts already on disk (that
would invalidate every artifact hash).

## Each fact once: membership status is derived (2026-10-03)

`corpus_members` no longer stores a status. The view `vw_corpus_members`
derives it from the video: `added` → `queued`, `ingested` → `ingested`,
`ignored` → `ignored`, anything else → `failed`. The video's `status` and `last_error` are the one
record of what happened.

**Why:** architecture.md, "Surfaces and stores": state never lives in two
places. The stored copy could disagree (a metadata failure left members
`queued` while the video was `failed`).
**Rules out:** writing a status on membership rows.

## One history pattern per kind of table (2026-10-03)

| Kind | Tables | Rule |
|---|---|---|
| master data | `sources`, `corpora`, `corpus_members`, `review_answers`, `feeds`, `source_skips` and the list tables | mutable; `version` bumps on every update; a trigger writes every changed column to `change_log` (old value, new value, row version); list tables are written position by position and log each element added or removed (an element that moves counts as removed and added) |
| decisions | `review_verdicts`, `speaker_verdicts`, `corrections`, `concept_verdicts`, `moment_verdicts`, `line_speaker_verdicts`, `directive_verdicts` | append-only (a trigger aborts UPDATE and DELETE); an answer given again or changed is a new row; the newest row per slot is in force (`vw_current_*`) |
| evidence | `fetch_attempts`, `change_log` | append-only |
| runs | `runs` | one row per pipeline run (`ytlm run`), opened `running` and closed once as `ok` or `error` |
| derived state | `artifacts`, `segments`, `segments_fts`, `cleaned_segments`, `cleaned_segments_fts`, `english_segments`, `english_segments_fts`, `model_suggestions`, `model_suggestion_candidates` | rebuilt from files; no history |
| coordination | `locks` | deleted when released; no history |

A verdict that lands again unchanged (a re-run `review apply`) adds no
row. The correction memory reclassified by a newer rule
(`review.rekind_corrections`) writes the new kind forward as a new row.

**Why:** architecture.md, "History and identity": decisions are
append-only, undo writes forward, master data keeps a field-level change
log by trigger.
**Rules out:** `UPDATE` of a verdict, a speaker name or a memory rule.

## A verdict carries the content hash of what it judged (2026-10-03)

`review_verdicts.subject_sha256` is the SHA-256 of canonical JSON (keys
sorted, no whitespace, UTF-8, `db.canonical_sha256`) of what was judged,
with the type included and the review key left out
(`review.subject_sha256`): an ambiguity is
`{"type": "ambiguity", "video_id", "span": <normalized span>}`, a speaker
question `{"type": "speaker", "video_id", "role"}`. When a new verdict for
the same key judged different content, `previous_subject_sha256` holds the
old hash (lineage: new hash → old hash).

The verdict in force is still found by its key and re-placed by key and
span, as [review.md](review.md) and
[transcript-cleanup.md](transcript-cleanup.md) ("Verdicts already
applied") decide. Keying the lookup on the hash instead is an owner's
call. Keep key + span (Ruled 2026-10-03) (owner: "Keep key + span"); the hash is stored for lineage only. This is a documented exception to metalm architecture.md#history-and-identity ("approvals key on it"), listed in [README.md](README.md#grandfathered-exceptions).

**Why:** architecture.md, "History and identity": approvals key on a
content hash so a cosmetic change never reopens a question, and edits
keep lineage.
**Rules out:** recomputing a stored hash when a key is renumbered.

## Migrations: user_version, a verified backup, one transaction (2026-10-03)

The schema version is `PRAGMA user_version` (`db.USER_VERSION`, now 19; a
database made before it was tracked reads 0 and has the v1 schema, frozen
in `tests/fixtures/schema_v1.sql`). On open, `db.migrate`:

1. declines a database whose version is newer than this code
   (`NewerDatabase`; nothing is touched);
2. gives a new, empty file the whole schema in one transaction;
3. upgrades an older database in place: first a backup through SQLite's
   backup API to `<db folder>/backups/<db file stem>-<UTC timestamp>-before-v<target>.sqlite`
   (`db.BACKUPS_DIRNAME`, in `src/corpuslm/db.py`), verified with
   `PRAGMA integrity_check` and a row count of every owner table
   (`review_verdicts`, `speaker_verdicts`, `corrections`); then the rebuild
   in one `BEGIN IMMEDIATE … COMMIT` with `PRAGMA foreign_key_check`
   before the commit and `user_version` set inside it; then
   `PRAGMA integrity_check` and the owner-table counts again. Any failure
   rolls back and names the backup (`MigrationFailed`).

The v4 → v5 step is additive: after the verified backup it creates `review_answers` and its
change-log trigger in one transaction, sets `user_version` 5 inside it, and checks that no owner
row changed (`review_answers` is counted with the owner tables, so a backup carries it from
then on). The v2 and v3 rebuilds end at the current schema, so they create it too.

The v1 → v2 rebuild renames each v1 table to `legacy_v1_<name>`, creates
the v2 tables, copies every row, drops the legacy tables, rebuilds the FTS
index, then creates triggers and views (so the copy writes no change-log
rows). A v1 `perspective` of `''` becomes NULL: it was the column default,
so it meant "not known yet". A v1 database made before the detail columns
existed gains them first.

The v5 → v6 step is additive too: after the verified backup it creates `model_suggestions` and
`model_suggestion_candidates` (both empty) in one transaction and sets `user_version` 6 inside it;
a v4 database takes both additive steps in one transaction. Neither is an owner table, so the
owner counts are unchanged by construction and still checked.

The v6 → v7 step is additive too: after the verified backup it creates `feeds` and `source_skips`
(both empty) with their change-log triggers in one transaction and sets `user_version` 7 inside
it; a v4 or v5 database takes the earlier additive steps in the same transaction. Neither new table
is an owner table, so the owner counts are unchanged by construction and still checked.

The v7 → v8 step is additive too: after the verified backup it creates `cleaned_segments`, its FTS5 index
`cleaned_segments_fts` and the three triggers that keep them in step (all empty) in one transaction and
sets `user_version` 8 inside it; an older additive database takes the earlier steps in the same
transaction. Neither new table is an owner table, so the owner counts are unchanged by
construction and still checked. `beelm corpus index` fills them from the transcripts already built
(no model).

The v8 → v9 step rebuilds `sources`, because a SQLite `CHECK` cannot be altered in place and the
`status` check now allows `ignored`. After the verified backup, in one transaction with foreign keys
off: every trigger and view is dropped (SQLite will not rename a table while one names it), a table
`sources_v9` is created from `db.SOURCES_TABLE`, every row is copied by column name (so the column
order becomes the fresh schema's), `sources` is dropped, `sources_v9` is renamed `sources`, and
`SCHEMA` recreates the triggers and views (the copy writes no change-log rows).
`PRAGMA foreign_key_check` runs before the commit; then `integrity_check` and the row count of
every table (the author tables and every other table included) are compared with the counts taken
before. An older additive database takes the earlier steps in the same transaction. No row changes
its status: `ignored` is only ever set by a tool afterwards.

The v9 → v10 step is additive: after the verified backup it creates `claims` and its index
`claims_source` (empty) in one transaction and sets `user_version` 10 inside it; an older additive
database takes the earlier steps in the same transaction. The row count of every table is compared
with the counts taken before, as the v8 → v9 step does: nothing but the new table may change.
`corpuslm claims build` (billed) and `corpuslm claims import-digests` (no model) fill it.

The v10 → v11 step rebuilds `sources` again, exactly as the v8 → v9 step does
(`db._rebuild_sources_script`), because the `kind` check now allows `text`. Every table's row
count is compared before and after; no row changes its kind.

The v16 → v17 step rebuilds `sources` once more, exactly as the v8 → v9 and v10 → v11 steps do
(`db._rebuild_sources_script`), because the `kind` check now allows `vimeo` and `file` and the
`metadata_source` check allows `vimeo` and `ffprobe` (nagarkar/corpuslm#84). Every table's row count
is compared before and after; no row changes its kind. Proof on a copy of the real database
(2026-10-19, 315 sources: 208 YouTube, 106 Bee, 1 text): the backup was written first and verified,
every one of the 920,018 rows in every table kept its table's count, no source changed its kind,
`foreign_key_check` was empty, `integrity_check` read `ok`, and the 50 triggers and views were
unchanged.

The v11 → v12 step is additive: after the verified backup it creates `concepts`, `claim_concepts`
and `concept_verdicts` (all empty) with the view `vw_current_concept_verdicts` and the append-only
trigger of `concept_verdicts`, in one transaction, and sets `user_version` 12 inside it.
`concept_verdicts` is an owner table from then on. `corpuslm concepts build` fills the derived
tables; the owner's taps fill the verdicts.

The v12 → v13 step is additive: after the verified backup it creates `moments` and
`moment_verdicts` (both empty) with the view `vw_current_moment_verdicts` and the append-only
trigger of `moment_verdicts`, in one transaction, and sets `user_version` 13 inside it.
`moment_verdicts` is an owner table from then on. `corpuslm moments import` and `corpuslm moments
propose` fill `moments`; the owner's taps fill the verdicts.

The v13 → v14 step is additive: after the verified backup it creates `bodies_of_work` (empty)
with its change-log trigger, in one transaction, and sets `user_version` 14 inside it. `corpuslm
body add` fills it.

The v14 → v15 step is additive: after the verified backup it creates `monologues` (with its
change-log trigger), `monologue_moments`, `monologue_bodies` and `monologue_runs` (all empty) in
one transaction and sets `user_version` 15 inside it. `corpuslm monologue new` fills them.

The v15 → v16 step is additive: after the verified backup it creates `line_speakers` and
`line_speaker_verdicts` (both empty) with the view `vw_current_line_speaker_verdicts` and the
append-only trigger of `line_speaker_verdicts`, in one transaction, and sets `user_version` 16
inside it. `line_speaker_verdicts` is an owner table from then on. `corpuslm speakers attribute`
fills `line_speakers`; the owner's picks fill the verdicts.

The v17 → v18 step (nagarkar/corpuslm#86) rebuilds `claims` exactly as the v16 → v17 step rebuilds
`sources` (a CHECK cannot be altered in place): after the verified backup, a new table from
`CLAIMS_TABLE` whose `kind` CHECK allows `directive` and which carries the nullable `addressee` and
`heard` columns, every row copied by column name (the two new columns read NULL), the old table
dropped and the new one renamed; it creates `directive_verdicts` (empty) with the view
`vw_current_directive_verdicts` and the append-only trigger of `directive_verdicts`; all in one
transaction with `foreign_key_check` before COMMIT and `user_version` 18 set inside it.

The v18 → v19 step (nagarkar/corpuslm#164) is additive: after the verified backup it adds the nullable
`segments.language` (NULL on every existing row, because nobody recorded it) and creates
`english_segments`, its FTS5 index and its three triggers (all empty) in one transaction, with
`user_version` 19 set inside it.
`directive_verdicts` is an owner table from then on. The Bee claim pass (`corpuslm claims build
--kind bee`) is where directives first appear.

Proof of the v14 → v15 step on a copy of the real database (2026-10-13, taken at version 10 at
the end of the YouTube claim pass, so the copy took the v11 to v15 steps in one transaction; 300
sources, 30,462 claims): the backup was written first and verified, every one of the 843,517 rows
in every table kept its table's count, the four new tables appeared empty, `foreign_key_check` was
empty, `integrity_check` read `ok`, and the triggers and views went from 39 to 47. On the same
copy, after `moments import`, `monologue new first-walk` with two imported moments attached read
`none` in `status`, and `monologue run --dry-run` priced the first run at a fraction of a cent on
the cheap tier.

Proof of the v13 → v14 step on a copy of the real database (2026-10-13, taken at version 10 while
the YouTube claim pass was running, so the copy took the v11 to v14 steps in one transaction; 300
sources, 27,731 claims): the backup was written first and verified, every one of the 840,754 rows
in every table kept its table's count, `bodies_of_work` appeared empty, `foreign_key_check` was
empty, `integrity_check` read `ok`, and the triggers and views went from 39 to 46. On the same
copy, `body add SMSTTD --text text:smsttd` named the standing body with its manuscript, and
`sheet draft --dry-run` priced the draft at a fraction of a cent before any claims exist for the
text source.

Proof of the v12 → v13 step on a copy of the real database (2026-10-13, taken at version 10 while
the first YouTube claim pass was running, so the copy took the v11, v12 and v13 steps in one
transaction; 300 sources, 23,716 claims): the backup was written first and verified, every one of
the 836,720 rows in every table kept its table's count, the five new tables appeared empty,
`foreign_key_check` was empty, `integrity_check` read `ok`, and the triggers and views went from
39 to 45. On the same copy, `moments import` turned the owner's five note files into 83 approved
moments across 22 conversations with nothing unknown or unranged, and `moments propose --dry-run`
estimated the first proposal pass over the 246 sources with claims at 246 calls, about $0.43, on
the cheap tier.

Proof of the v11 → v12 step on a copy of the real database (2026-10-13, taken at version 10 while
the first claim pass was running, so the copy took the v10 → v11 and v11 → v12 steps in one
transaction; 300 sources, 18,223 claims): the backup was written first and verified, every one of
the 831,181 rows in every table kept its table's count, the three new tables appeared empty,
`foreign_key_check` was empty, `integrity_check` read `ok`, and the triggers and views went from
39 to 42 (the new view and the two append-only triggers). On the same copy, `concepts build
--dry-run` estimated the first concept pass over the 200 sources with claims at 278 calls, about
$0.38, on the cheap tier.

Proof of the v10 → v11 step on a copy of the real database (2026-10-13, 300 sources: 198 YouTube,
102 Bee, 14,156 claims at the time of the copy): the backup was written first and verified
(`user_version` 10, `integrity_check` ok), every one of the 827,066 rows in every table kept its
table's count, no source changed its kind, `foreign_key_check` was empty, `integrity_check` read
`ok`, and the 39 triggers and views were unchanged. On the same copy, `text import` of the SMSTTD
export made the source `text:smsttd` with 185 sections and 1,476 paragraphs (78,311 words), and
`claims build --dry-run` estimated its claim pass at 185 calls, about $0.17, on the cheap tier.

Proof of the v9 → v10 step on a copy of the real database (2026-10-13, 299 sources: 197 YouTube,
102 Bee): the backup was written first and verified (`user_version` 9, `integrity_check` ok), the
only table that changed was the new one (`claims` appeared empty), every one of the 545,944 rows in
the 26 other tables kept its table's count, `foreign_key_check` was empty, `integrity_check` read
`ok`, and the 39 triggers and views were unchanged. On the same copy, `claims import-digests`
turned the 100 existing digests into 11,546 claims with none dropped (97 videos have no digest
yet), and `claims build --dry-run` estimated the first Bee pass at 356 calls, about $0.18, and the
remaining 97 videos at 715 calls, about $0.46, on the cheap tier.

Proof of the v8 → v9 step on a copy of the real database (2026-10-11, 299 sources: 197 YouTube,
102 Bee): the backup was written first and verified, every one of the 807,544 rows in every table
kept its table's count, `foreign_key_check` was empty, `integrity_check` read `ok`, the triggers
and views were the same set as before, and every source kept its status (all 299 `ingested`).

Proof of the v7 → v8 step on a copy of the real database (2026-10-10): the backup was written first and
verified, the only tables that changed were the two new ones (both appeared empty), every other
table kept its row count (464,676 rows in all, 223,589 of them raw segments), and `integrity_check`
read `ok`.

Proof of the v6 → v7 step on a copy of the real database (2026-10-10): the backup was written first
and verified, the only tables that changed were the two new ones (both appeared empty), every
other table kept its row count (229,340 rows in all), and `integrity_check` read `ok`.

Proof of the v5 → v6 step on a copy of the real database (2026-10-10, 293 sources: 191 YouTube,
102 Bee): the backup was written first and verified, the only tables that changed were the two
new ones (both appeared empty), every other table kept its row count (214,557 segments, 694
review verdicts, 113 speaker verdicts, 582 corrections, no waiting answers), and `integrity_check`
read `ok`.

Proof of the v4 → v5 step on a copy of the real database (2026-10-09, 293 sources): every table kept its row count (214,557 segments, 597 review verdicts, 30 speaker verdicts, 580 corrections), `review_answers` appeared empty, `integrity_check` read `ok`, and the backup was written first.

Retention (Ruled 2026-10-03, "keep the newest three"): after a new backup
passes `PRAGMA integrity_check` and the row counts, `db.prune_backups`
deletes all but the three newest files in `<workspace>/backups/` that
match the backup name pattern (`<db file stem>-<YYYYMMDDTHHMMSSZ>-<label>[-<n>].sqlite`;
`db.BACKUPS_KEPT = 3` in `src/corpuslm/db.py`); any other file there is left
alone. The board of the verb that opened the database says, under
`migration`, which backups were deleted (`backups_deleted`).

Proof on a copy of the real workspace database (2026-10-03, 175 videos):
every table kept its row count; the 559 review verdicts, 21 speaker
verdicts, 552 corrections and 173,764 segments hashed the same before and
after; every video's tags, topics and people read back equal; the derived
membership status equalled the stored one for all 173 members.

**Why:** coding.md, "Storage and migrations" (user_version, one explicit
transaction, nullable without default where NULL is the honest history)
and operations.md (no irreplaceable database without a verified backup).
**Rules out:** `ALTER TABLE` outside a tracked migration; a migration with
no backup.

## Tables

Every table but `locks`, `segments`, `segments_fts`, `cleaned_segments`, `cleaned_segments_fts`, `english_segments` and `english_segments_fts` starts with the
knowledge-object base, written `(base)` below: `id TEXT` primary key,
`version INTEGER` (from 1), `created_at TEXT` (ISO UTC), `created_by TEXT`
(the client: cli, runner, digest, podlm, authorlm, migration, trigger),
`schema_version TEXT` (the row's schema, now `2`), `metadata TEXT` (a JSON
object). Null is "no" unless marked.

### `sources`

History: master.

| column | type | null | meaning |
|---|---|---|---|
| (base) | | | |
| kind | TEXT | no | one of `youtube`, `bee`, `text` (a manuscript, paper or book imported from a markdown export, corpuslm.text_source), `vimeo` (a Vimeo video, id `vimeo:<numeric id>`), `file` (a media file copied into ytlm's workspace, id `file:<first 16 hex of its sha256>`) |
| locator | TEXT | no | where the source lives: the watch URL (youtube), the Vimeo URL with its `?h=` hash when unlisted (vimeo), empty for a file (its media lives under ytlm's `videos/file-<hash>/`), a workspace-relative file path (bee), or the export file's path (text). Surfaces link a source from this column at a second (`corpuslm.review_kinds.anchor_url`); none builds a URL from the id |
| title | TEXT | no | from the metadata provider |
| channel_id | TEXT | no | |
| channel_title | TEXT | no | |
| published_at | TEXT | no | ISO date, or `UNKNOWN` |
| duration_seconds | INTEGER | yes | NULL when unknown |
| description | TEXT | no | |
| thumbnail_url | TEXT | no | |
| language | TEXT | no | Data API defaultAudioLanguage |
| caption_language | TEXT | no | the track actually fetched |
| caption_kind | TEXT | no | one of ``, `manual`, `generated`, `none`, `unknown` |
| metadata_source | TEXT | no | one of ``, `dataapi`, `oembed`, `vimeo` (yt-dlp over Vimeo), `ffprobe` (a file's duration) |
| has_caption_track | INTEGER | yes | 0 or 1; NULL when no provider said |
| status | TEXT | no | one of `added`, `ingested`, `no_captions`, `unavailable`, `failed`, `ignored` (the owner set it aside: kept whole, excluded from everything the owner works from) |
| fetcher | TEXT | no | the caption fetcher that produced the transcript |
| transcript_state | TEXT | no | one of ``, `RAW`, `DETERMINISTIC-ONLY`, `LLM-CLEANED` |
| last_error | TEXT | no | the last failure, `''` after a success |
| perspective | TEXT | yes | the video's perspective; NULL until the digest or the owner sets it |

### `source_tags`

History: list `tags` of `sources`.

| column | type | null | meaning |
|---|---|---|---|
| (base) | | | |
| source_id | TEXT | no | the video |
| position | INTEGER | no | order in the list, from 0 |
| tag | TEXT | no | one Data API tag |

### `source_topics`

History: list `topics` of `sources`.

| column | type | null | meaning |
|---|---|---|---|
| (base) | | | |
| source_id | TEXT | no | the video |
| position | INTEGER | no | order in the list, from 0 |
| topic | TEXT | no | one topic (the digest's, or the owner's) |

### `source_people`

History: list `people` of `sources`.

| column | type | null | meaning |
|---|---|---|---|
| (base) | | | |
| source_id | TEXT | no | the video |
| position | INTEGER | no | order in the list, from 0 |
| name | TEXT | no | a person in the video |
| role | TEXT | no | host, guest ... (`''` when none) |

### `source_feeds`

History: list `feeds` of `sources`.

The row's `created_at` is the date the
video was found through that source (nagarkar/ytlm#61).

| column | type | null | meaning |
|---|---|---|---|
| (base) | | | |
| source_id | TEXT | no | the video |
| position | INTEGER | no | order in the list, from 0 |
| feed_id | TEXT | no | a playlist or channel id the source was found through |

### `feeds`

History: master.

The playlists and channels the owner tracks as inboxes (nagarkar/ytlm#21), one row each. A feed is
never a corpus and holds no corpus; a video's own `source_feeds` rows say which feeds it was found
through. `created_at` is the date the feed was added; the title is read once from YouTube when it is
added.

| column | type | null | meaning |
|---|---|---|---|
| (base) | | | |
| feed_id | TEXT | no | the YouTube playlist or channel id; unique, not empty |
| kind | TEXT | no | one of `playlist`, `channel` |
| title | TEXT | no | the title YouTube gives it (`''` when not read) |
| last_scanned_at | TEXT | yes | when a scan last listed it (ISO UTC); NULL when it never was |

### `source_skips`

History: master.

A video the owner chose not to bring in from a feed's scan. One row per video, never deleted: a
skip is lifted by setting `lifted_at` (`ytlm playlist unskip`), and a skip made again reuses the row
with the new reason and date, the change log keeping the old ones. `source_id` is not a foreign key
to `sources`: a skipped video is, by definition, not in the catalog.

| column | type | null | meaning |
|---|---|---|---|
| (base) | | | |
| source_id | TEXT | no | the video's YouTube id; unique, not empty |
| feed_id | TEXT | yes | the tracked feed the scan was listing when it was skipped; NULL when skipped by hand |
| title | TEXT | no | the video's title when it was skipped (`''` when not known), so a scan can name it |
| reason | TEXT | no | why, in words; not empty |
| skipped_at | TEXT | no | when it was skipped (ISO UTC) |
| lifted_at | TEXT | yes | when the skip was reversed (ISO UTC); NULL while it is in force |

### `corpora`

History: master.

| column | type | null | meaning |
|---|---|---|---|
| (base) | | | |
| name | TEXT | no | unique; matched without regard to case |
| person | TEXT | no | |
| subject | TEXT | no | |
| auto_ingest | INTEGER | no | 0 or 1 |
| llm_cleanup | INTEGER | no | 0 or 1; the per-corpus off switch for AI cleanup |

### `corpus_topics`

History: list `topic` of `corpora`.

| column | type | null | meaning |
|---|---|---|---|
| (base) | | | |
| corpus_id | TEXT | no | the corpus |
| position | INTEGER | no | order in the list, from 0 |
| topic | TEXT | no | one topic |

### `corpus_perspectives`

History: list `perspective` of `corpora`.

| column | type | null | meaning |
|---|---|---|---|
| (base) | | | |
| corpus_id | TEXT | no | the corpus |
| position | INTEGER | no | order in the list, from 0 |
| perspective | TEXT | no | one perspective |

### `corpus_members`

History: master.

| column | type | null | meaning |
|---|---|---|---|
| (base) | | | |
| corpus_id | TEXT | no | the corpus |
| source_id | TEXT | no | the video; unique with corpus_id |
| reason | TEXT | no | one of `author`, `discovered`, `consumer` |

`Store.remove_member` takes one video out of one corpus: in one transaction it writes a
`change_log` row (`column_name` `membership`, old value the corpus, source, reason and the date and
client that added it, no new value, `created_by` the client that removed it) and deletes the row.
The video and its other memberships are left alone.

`Store.remove_feed` stops tracking a feed: in one transaction the feed id leaves the `feeds` list of
every source that carries it (the list writer logs each removal), the skips made through the feed
are deleted, and the feed row is deleted; each deleted row leaves a `change_log` row (`column_name`
`row`, old value the row's columns, no new value). Sources, segments and memberships are kept.

A merge (`Store.merge_corpora`) moves a membership by changing its `corpus_id` and
setting `metadata.merged_from` to the folded corpus's id, so the change log records the
move. The folded corpus's row, lists and members, whole, are appended to the target
corpus's `metadata.merged_from` before the folded rows are deleted: nothing a corpus
held is lost with its row.

### `monologues`

History: master.

A monologue (corpuslm.monologues): the first artifact, made from a set of moments and the bodies
of work it draws on by a recipe. Its moments and bodies are the two tables below. It is one file,
`<name>.md`, of its series: the authorlm manuscript named here (`SpiritualHindu`), which holds
every monologue of the series as files and shares one Doc, style guide and concept graph. The
series' folder is wherever authorlm has it registered; corpuslm finds it through authorlm, never
by listing folders. The series' `about.md` tab is rebuilt from these tables on every run.

| column | type | null | meaning |
|---|---|---|---|
| (base) | | | |
| name | TEXT | no | the owner's short name; unique |
| title | TEXT | no | the working title, `''` until one is given or proposed |
| brief | TEXT | no | what it is about, in the owner's words; may be empty |
| manuscript | TEXT | no | its series: the authorlm manuscript it is a file of, set by `monologue new` |
| directory | TEXT | no | not written since 2026-10-17 (the folder is authorlm's to know); dropped at the next schema step |
| state | TEXT | no | one of `open`, `recorded`, `archived` |

### `monologue_moments`

History: derived.

The moments a monologue draws on, by the moment's subject (source and span), so a rebuild of
the proposals never loses one. What a run used is also kept in the run's ingredients.

| column | type | null | meaning |
|---|---|---|---|
| monologue_id | TEXT | no | the monologue |
| source_id | TEXT | no | the moment's source |
| subject_sha256 | TEXT | no | the moment's subject hash |

### `monologue_bodies`

History: derived.

The bodies of work a monologue draws on; the history `body list` reads.

| column | type | null | meaning |
|---|---|---|---|
| monologue_id | TEXT | no | the monologue |
| body_id | TEXT | no | the body of work |

### `monologue_runs`

History: derived.

One row per recipe run, keyed by the ingredients hash: the same ingredients never run twice. Kept,
never rewritten by code: the runs table is the history; the monologue's file in its series' Doc
shows the latest run and is rewritten whole by the next.

| column | type | null | meaning |
|---|---|---|---|
| (base) | | | |
| monologue_id | TEXT | no | the monologue |
| number | INTEGER | no | the run's number within the monologue, from 1 |
| ingredients_sha256 | TEXT | no | the hash of the ingredients |
| ingredients | TEXT | no | JSON object: the ingredients as hashed (recipe, model, moments, bodies) |
| recipe | TEXT | no | the recipe prompt's id |
| recipe_sha256 | TEXT | no | the recipe prompt's hash |
| model | TEXT | no | the model |
| prior_run_id | TEXT | no | the run whose settled text was the style guide, `''` for a fresh one |
| fresh | INTEGER | no | 0 or 1: 1 when `--fresh` dropped the prior |
| title | TEXT | no | the title the run proposed |
| prior | TEXT | no | the settled script, with the owner's edits, the run was given as its style guide; `''` for a fresh or first run |
| output | TEXT | no | the script as the model returned it, paragraphs separated by blank lines |
| tab | TEXT | no | the monologue's file in its series (`<name>.md`; `script.md` in runs made before 2026-10-17), `''` when not written |
| tokens_in | INTEGER | no | |
| tokens_out | INTEGER | no | |
| cost_usd | REAL | no | |

### `bodies_of_work`

History: master.

A body of work (corpuslm.bodies): a reference a monologue draws on. A standing one (a manuscript
as a text source, or a corpus) carries a perspective sheet in its own manuscript's tab; an
occasional one (a single source) does not. Exactly one of `text_source_id`, `corpus_id` and
`source_id` is set. The history of use is written by the monologues that drew on it (`last_used_at`).

| column | type | null | meaning |
|---|---|---|---|
| (base) | | | |
| name | TEXT | no | the owner's name for it; unique |
| kind | TEXT | no | one of `standing`, `occasional` |
| text_source_id | TEXT | yes | the text source (a manuscript export) it is, when it is one |
| corpus_id | TEXT | yes | the corpus it is, when it is one |
| source_id | TEXT | yes | the single source it is, when it is one |
| note | TEXT | no | the owner's commitments note, in the owner's words |
| manuscript | TEXT | no | the authorlm manuscript whose tab holds the sheet; `''` when none |
| directory | TEXT | no | that manuscript's folder; `''` when none |
| sheet_sha256 | TEXT | no | the hash of the resolved sheet text, the sheet version; `''` when none |
| last_used_at | TEXT | no | when a monologue last drew on it; `''` when never |

### `review_answers`

History: master.

What the review page saved and `review apply` has not yet landed: one row per
(corpus, card), mutable (a card answered again replaces its row; the change log keeps
the old values). `review apply` lands each answer as verdict rows
(`review_verdicts`, the record) and then deletes it, so the table only ever holds
answers not yet landed. A card's id is a hash of the corpus id, so a merged-away
corpus's answers are carried in the target's `metadata.merged_from` and deleted.

| column | type | null | meaning |
|---|---|---|---|
| (base) | | | |
| corpus_id | TEXT | no | the corpus the page was showing; unique with card_id |
| card_id | TEXT | no | the card's id on the page (`review_page.page_data`), not empty |
| verdict | TEXT | no | what the owner tapped or typed; `''` when the tap was undone |
| answered_at | TEXT | no | when the page saved it (ISO UTC) |

### `model_suggestions`

History: derived.

The AI cleanup's top suggestion for one ambiguity, copied from the source's AI cleanup
artifact (`corpuslm.model_suggestions`): one row per (source, review key). Rebuilt with the
artifact: a rebuilt artifact replaces every row of its source, and a second `suggestions record`
writes nothing. The suggestion is the model's own pick, never the owner's resolution. A review
key (`amb-0001`) names the ambiguity inside one source; a source that is rebuilt may number its
ambiguities differently, which is why the rows carry the hash of the artifact they came from.

| column | type | null | meaning |
|---|---|---|---|
| (base) | | | |
| source_id | TEXT | no | the source the ambiguity is in; unique with key |
| key | TEXT | no | the review key, `amb-NNNN`, not empty |
| span_norm | TEXT | no | the words as heard, normalized (`identity.normalize_span`): what a review card is keyed on |
| suggestion | TEXT | no | the candidate the model picked, spelled as it spelled it |
| suggestion_probability | REAL | yes | the model's probability for its pick, 0 to 1; NULL when the model gave none (a reply from the first prompt gave one confidence, not probabilities) |
| model | TEXT | no | the model that cleaned the source (`passes.pass3.model`), `''` when the document records none |
| artifact_sha256 | TEXT | no | SHA-256 of the AI cleanup artifact the row was read from (64 characters) |

### `model_suggestion_candidates`

History: derived.

The candidates of one suggestion, one row per candidate in the model's order (the list is rows,
not JSON).

| column | type | null | meaning |
|---|---|---|---|
| (base) | | | |
| suggestion_id | TEXT | no | the `model_suggestions` row; unique with position |
| position | INTEGER | no | order in the list, from 0 |
| candidate | TEXT | no | one candidate the model offered |
| probability | REAL | yes | the model's probability for this candidate, 0 to 1; NULL when the model gave none |

### `fetch_attempts`

History: append-only.

| column | type | null | meaning |
|---|---|---|---|
| (base) | | | |
| source_id | TEXT | no | the video |
| fetcher | TEXT | no | the fetcher or `metadata:<provider>` |
| outcome | TEXT | no | one of `ok`, `skipped`, `none`, `error` |
| detail | TEXT | no | the reason, at most 500 characters |

### `artifacts`

History: derived.

| column | type | null | meaning |
|---|---|---|---|
| (base) | | | |
| source_id | TEXT | yes | the owning video; exactly one of source_id and corpus_id is set |
| corpus_id | TEXT | yes | the owning corpus (its note) |
| owner | TEXT | yes | generated: source_id or corpus_id, never stored |
| node | TEXT | no | the graph node; unique per owner |
| path | TEXT | no | relative to the workspace root, `''` when the artifact is in the database |
| sha256 | TEXT | no | hash of the artifact's bytes |
| state | TEXT | no | one of `built`, `stale`, `failed`, `skipped` |
| inputs | TEXT | no | JSON object: upstream node → sha256 |
| provenance | TEXT | no | JSON object: how it was built |

### `review_verdicts`

History: append-only.

| column | type | null | meaning |
|---|---|---|---|
| (base) | | | |
| source_id | TEXT | no | the video |
| key | TEXT | no | the review key (`amb-NNNN`, `spk-N`, `spk:ROLE`); names the slot |
| kind | TEXT | no | one of `ambiguity`, `speaker` |
| verdict | TEXT | no | the chosen candidate, the name, or `skip` |
| span | TEXT | no | the ambiguous span, for re-anchoring |
| role | TEXT | no | for speaker verdicts |
| source | TEXT | no | one of `review file`, `phone page` |
| applied_at | TEXT | no | when the owner's answer landed |
| subject_sha256 | TEXT | no | content hash of what was judged (64 hex) |
| previous_subject_sha256 | TEXT | yes | the slot's previous hash when it differs (lineage) |

### `speaker_verdicts`

History: append-only.

| column | type | null | meaning |
|---|---|---|---|
| (base) | | | |
| source_id | TEXT | no | the video |
| role | TEXT | no | the speaker role |
| name | TEXT | no | the owner's name for it |

### `corrections`

History: append-only.

| column | type | null | meaning |
|---|---|---|---|
| (base) | | | |
| span_norm | TEXT | no | the correction memory key: the span lowercased, punctuation stripped |
| verdict | TEXT | no | the owner's chosen candidate or name |
| kind | TEXT | no | one of `term`, `reading` (the stored name of the ordinary-correction kind) |
| origin_source | TEXT | no | the video the verdict was given on |
| origin_key | TEXT | no | its review key |

### `runs`

History: runs.

| column | type | null | meaning |
|---|---|---|---|
| (base) | | | |
| scope | TEXT | no | `workspace`, `corpus:<id>` or `sources:<n>` |
| status | TEXT | no | one of `running`, `ok`, `error`; `error` when any item failed or the run itself stopped |
| started_at | TEXT | no | |
| finished_at | TEXT | yes | NULL exactly while `running` |
| sources | INTEGER | yes | sources in scope |
| failed_items | INTEGER | yes | sources with an error |
| detail | TEXT | no | why the run itself stopped, else `''` |

### `change_log`

History: append-only.

| column | type | null | meaning |
|---|---|---|---|
| (base) | | | |
| table_name | TEXT | no | the master or list table |
| row_id | TEXT | no | the master row's id (for a list, its parent's) |
| column_name | TEXT | no | the column, or the list's name |
| old_value | ANY | yes | NULL for a list element added |
| new_value | ANY | yes | NULL for a list element removed |
| row_version | INTEGER | yes | the master row's version after the change; NULL for lists |

### `locks`

History: coordination.

| column | type | null | meaning |
|---|---|---|---|
| owner | TEXT | no | the video or corpus id being built |
| holder | TEXT | no | `host:pid` of the runner |
| acquired_at | TEXT | no | |
| expires_at | TEXT | no | |

### `claims`

History: derived.

What a source claims (corpuslm.claims): one short sentence per claim, a restatement in a model's
words, with the segment positions that support it. One list per source, rebuilt whole by the claim
pass or filled once by the digest import; the source's `artifacts` row for node `claims` records
the inputs the list was built from. No row ever links one claim to another.

| column | type | null | meaning |
|---|---|---|---|
| (base) | | | |
| source_id | TEXT | no | the source |
| position | INTEGER | no | the claim's place in the source's list, from 0 |
| section | INTEGER | no | the claim-pass section the claim came from, from 0 |
| segments | TEXT | no | JSON list of the supporting segment positions, clearest first, at most six |
| text | TEXT | no | the claim, 25 words or fewer |
| kind | TEXT | no | one of `assertion`, `definition`, `example`, `story`, `question`, `prediction`, `disagreement`, `directive` (an instruction, guidance or commitment the owner spoke, from the Bee claims prompt; corpuslm.directives) |
| speaker | TEXT | no | the speaker label on the cited lines, `''` when none |
| build_key | TEXT | no | the hash of the pass's inputs (text, prompt, model, section size) |
| run_id | TEXT | no | the run that built it, `''` when none |
| addressee | TEXT | yes | a directive's addressee, decided by the directive gate (corpuslm.directives): `computer` when Computer is to act on it (an utterance addressed to the wake word "Computer", guidance such as "we should", or a plain instruction spoken alone), `self` for a note to the owner (a first-person promise); NULL on every other kind |
| heard | TEXT | yes | a directive's words as heard, verbatim; NULL on every other kind |

### `concepts`

History: derived.

The lexicon derived from claims (corpuslm.concepts): one row per recurring phrase or idea the
concept pass named across claims. In, out or boundary is derived at read time from the counts,
the gate in the settings file and the owner's current verdict; it is never stored.

| column | type | null | meaning |
|---|---|---|---|
| (base) | | | |
| key | TEXT | no | the label normalized (lowercase, single spaces); unique |
| label | TEXT | no | the label as first proposed |
| alternates | TEXT | no | JSON list of other surface forms the pass used for the same key |
| definition | TEXT | no | one line, `''` until a pass writes one |
| section_count | INTEGER | no | distinct (source, section) pairs whose claims carry it |
| claim_count | INTEGER | no | claims that carry it |
| source_count | INTEGER | no | distinct sources whose claims carry it |

### `claim_concepts`

History: derived.

Which concepts a claim uses, written by the concept pass; deleted with the claim.

| column | type | null | meaning |
|---|---|---|---|
| claim_id | TEXT | no | the claim; cascades on delete |
| concept_id | TEXT | no | the concept |
| build_key | TEXT | no | the hash of the pass's inputs that wrote the tag |

### `concept_verdicts`

History: append-only.

The owner's ruling on a boundary concept: in or out. The newest row per concept is in force
(`vw_current_concept_verdicts`) and wins over the gate.

| column | type | null | meaning |
|---|---|---|---|
| (base) | | | |
| concept_id | TEXT | no | the concept |
| verdict | TEXT | no | one of `in`, `out` |
| source | TEXT | no | one of `review file`, `phone page` (where it was answered) |
| applied_at | TEXT | no | when |

### `moments`

History: derived.

A moment (corpuslm.moments): one span of one source with a one-line insight, the building block
of a monologue. The model's proposals are rebuilt per source; imported ones (the owner's notes)
stay until the file is imported again. Approved, declined or proposed is derived from the verdict
in force for the moment's subject (its source and span), never stored.

| column | type | null | meaning |
|---|---|---|---|
| (base) | | | |
| source_id | TEXT | no | the source |
| first_position | INTEGER | no | the first segment of the span |
| last_position | INTEGER | no | the last segment of the span, never before the first |
| insight | TEXT | no | one line: what the moment shows |
| origin | TEXT | no | one of `import` (the owner's notes), `model` (the proposal pass) |
| subject_sha256 | TEXT | no | the hash of (source, first, last): the moment's name across rebuilds |
| build_key | TEXT | no | the hash of the pass's inputs, `''` for an import |

### `moment_verdicts`

History: append-only.

The owner's ruling on a moment: approved or declined. The newest row per (source, subject) is in
force (`vw_current_moment_verdicts`); a rebuild that proposes the same span keeps it.

| column | type | null | meaning |
|---|---|---|---|
| (base) | | | |
| source_id | TEXT | no | the source |
| subject_sha256 | TEXT | no | the moment's subject hash |
| verdict | TEXT | no | one of `approved`, `declined` |
| source | TEXT | no | one of `review file`, `phone page` (where it was answered) |
| applied_at | TEXT | no | when |

### `line_speakers`

History: derived.

Who spoke one line of a source whose recorder leaves lines unidentified (Bee's `Unknown`), as a
model picked it (corpuslm.line_speakers): a household name, or `media`, `other`, `noise`,
`unclear`, with the model's confidence. Rebuilt whole per source; a pick at or above
`[line_speakers].min_confidence` names the line in the transcript, a lower one goes to the owner.

| column | type | null | meaning |
|---|---|---|---|
| (base) | | | |
| source_id | TEXT | no | the source |
| position | INTEGER | no | the segment's position |
| name | TEXT | no | the pick |
| confidence | REAL | no | 0 to 1 |
| build_key | TEXT | no | the hash of the pass's inputs |

### `line_speaker_verdicts`

History: append-only.

The owner's pick for one line. The newest row per (source, position) is in force
(`vw_current_line_speaker_verdicts`) and always wins over the model's pick.

| column | type | null | meaning |
|---|---|---|---|
| (base) | | | |
| source_id | TEXT | no | the source |
| position | INTEGER | no | the segment's position |
| name | TEXT | no | who spoke the line |
| source | TEXT | no | one of `review file`, `phone page` |
| applied_at | TEXT | no | when it was recorded |

### `directive_verdicts`

History: append-only.

The owner's ruling on a directive claim (corpuslm.directives): confirm or decline. The newest row
per (source, subject) is in force (`vw_current_directive_verdicts`); the subject is the hash of the
source, the words as heard and the addressee, so a rebuild that extracts the same directive keeps
its ruling and never overwrites it.

| column | type | null | meaning |
|---|---|---|---|
| (base) | | | |
| source_id | TEXT | no | the source |
| subject_sha256 | TEXT | no | the directive's subject hash |
| verdict | TEXT | no | one of `confirm`, `decline` |
| source | TEXT | no | one of `review file`, `phone page` (where it was answered) |
| applied_at | TEXT | no | when |

### `segments`

History: derived.

| column | type | null | meaning |
|---|---|---|---|
| rowid | INTEGER | no | the FTS5 content rowid |
| source_id | TEXT | no | the video |
| position | INTEGER | no | the segment's `idx` in transcript.json |
| start_seconds | REAL | no | its `t0` |
| end_seconds | REAL | no | its `t1`, never before start_seconds |
| speaker | TEXT | no | |
| text | TEXT | no | |
| language | TEXT | yes | the one language the segment is spoken in (ISO 639-1); NULL when nobody recorded it |

`segments_fts` is the FTS5 index over `segments.text` (external content,
`unicode61`), kept in step by the triggers `segments_ai`, `segments_ad`,
`segments_au`.

### `cleaned_segments`

History: derived.

The cleaned transcript of a source whose raw lines are kept in `segments` and never overwritten
(Bee's: the owner's rule is that raw text is never overwritten). One row per segment of the source's
best transcript (the cleanup applied, the speaker names applied), rebuilt whole by
`Store.replace_cleaned_segments` whenever the transcript is rebuilt. A YouTube source has none: its
`segments` already hold the best transcript.

| column | type | null | meaning |
|---|---|---|---|
| rowid | INTEGER | no | the FTS5 content rowid |
| source_id | TEXT | no | the source |
| position | INTEGER | no | the segment's `idx` in the best transcript |
| start_seconds | REAL | no | its `t0` |
| end_seconds | REAL | no | its `t1`, never before start_seconds |
| speaker | TEXT | no | |
| text | TEXT | no | |

`cleaned_segments_fts` is the FTS5 index over `cleaned_segments.text` (external content,
`unicode61`), kept in step by the triggers `cleaned_segments_ai`, `cleaned_segments_ad`,
`cleaned_segments_au`. `Store.search_cleaned` answers with references only (source id, title, date,
second), never the text.

### `english_segments`

History: derived.

The full English transcript of a source not spoken only in English. One row for each row of
`segments`, with the same position and times: a stretch spoken in English is copied unchanged, any
other is translated (`segments.language` says which). Rebuilt whole by
`Store.replace_english_segments`, which raises when the rows do not pair with `segments`. New
`segments` rows remove them, since they were made from the old ones. A source
spoken only in English has none.

| column | type | null | meaning |
|---|---|---|---|
| rowid | INTEGER | no | the FTS5 content rowid |
| source_id | TEXT | no | the source |
| position | INTEGER | no | the position of the same stretch in `segments` |
| start_seconds | REAL | no | |
| end_seconds | REAL | no | never before start_seconds |
| speaker | TEXT | no | |
| text | TEXT | no | English |

`english_segments_fts` is the FTS5 index over `english_segments.text` (external content,
`unicode61`), kept in step by the triggers `english_segments_ai`, `english_segments_ad`,
`english_segments_au`. `Store.search` reads it beside `segments_fts` and marks a hit whose words are
a translation (`translated_from`).

## Views

### `vw_corpus_members` (view)

| column | type | null | meaning |
|---|---|---|---|
| id | TEXT | | the membership row |
| corpus_id | TEXT | | |
| source_id | TEXT | | |
| reason | TEXT | | |
| created_at | TEXT | | |
| member_status | | | `queued`, `ingested`, `failed` or `ignored`, from the video's status |

### `vw_search_segments` (view)

The search read path (FTS index → segment → video) flattened; search
joins `segments_fts` to it and filters a corpus with `EXISTS`. A video whose status is `ignored`
has no row here, so it has no search hits; its segments stay stored.

| column | type | null | meaning |
|---|---|---|---|
| segment_rowid | INTEGER | | joins `segments_fts.rowid` |
| source_id | TEXT | | |
| position | INTEGER | | |
| start_seconds | REAL | | |
| end_seconds | REAL | | |
| speaker | TEXT | | |
| text | TEXT | | |
| title | TEXT | | the video's title |

### `vw_current_review_verdicts` (view)

Every column of `review_verdicts`; the newest row per (source_id, key).

### `vw_current_speaker_verdicts` (view)

Every column of `speaker_verdicts`; the newest row per (source_id, role).

### `vw_current_concept_verdicts` (view)

Every column of `concept_verdicts`; the newest row per concept.

### `vw_current_moment_verdicts` (view)

Every column of `moment_verdicts`; the newest row per (source, subject).

### `vw_current_line_speaker_verdicts` (view)

Every column of `line_speaker_verdicts`; the newest row per (source, position).

### `vw_current_directive_verdicts` (view)

Every column of `directive_verdicts`; the newest row per (source, subject).

### `vw_current_corrections` (view)

Every column of `corrections`; the newest row per span_norm.

## Example rows

Invented values, in the shape the code writes (`db.ko_fields`,
`Store.append_review_verdict`, the run rows of `Store`). The base columns
`version`, `schema_version` and `metadata` are left out; `metadata` is a
JSON object such as `{"user": "author"}`.

`sources` (one ingested video; `id` is the YouTube id):

| id | created_at | created_by | url | title | published_at | duration_seconds | status | fetcher | caption_kind | transcript_state | last_error |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `Xq3vT9bLk2A` | `2026-09-21T03:30:12Z` | `cli` | `https://www.youtube.com/watch?v=Xq3vT9bLk2A` | `Talk 4: the three bodies` | `2024-11-02` | 2714 | `ingested` | `supadata` | `generated` | `LLM-CLEANED` | `` |
| `Pz0mR7cWq1E` | `2026-09-21T03:30:12Z` | `cli` | `https://www.youtube.com/watch?v=Pz0mR7cWq1E` | `Questions and answers` | `UNKNOWN` | NULL | `no_captions` | `` | `none` | `` | `` |

`review_verdicts` (the second row answers the same slot again after the
segment changed, so it carries the previous hash):

| id | created_by | source_id | key | kind | verdict | span | role | source | applied_at | subject_sha256 | previous_subject_sha256 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `ver-3f9a1c0d2b7e` | `cli` | `Xq3vT9bLk2A` | `amb-0007` | `ambiguity` | `Mitra` | `mithra` | `` | `phone page` | `2026-09-23T18:02:44Z` | `9c1e…` (64 hex) | NULL |
| `ver-a04d5e6f7788` | `cli` | `Xq3vT9bLk2A` | `amb-0007` | `ambiguity` | `Mitra` | `mithra` | `` | `review file` | `2026-09-30T08:15:03Z` | `4b72…` (64 hex) | `9c1e…` |
| `ver-11c2d3e4f5a6` | `cli` | `Xq3vT9bLk2A` | `spk:host` | `speaker` | `Swami A.` | `` | `host` | `review file` | `2026-09-23T18:05:10Z` | `e0d8…` (64 hex) | NULL |

`runs`:

| id | created_by | scope | status | started_at | finished_at | sources | failed_items | detail |
|---|---|---|---|---|---|---|---|---|
| `run-5b0e8a7c9d10` | `runner` | `workspace` | `ok` | `2026-09-30T03:30:00Z` | `2026-09-30T03:41:27Z` | 12 | 0 | `` |
| `run-c7d6e5f4a3b2` | `runner` | `corpus:cor-8e21f04b6a93` | `error` | `2026-10-01T03:30:00Z` | `2026-10-01T03:33:05Z` | 4 | 1 | `` |
| `run-0a1b2c3d4e5f` | `cli` | `sources:1` | `running` | `2026-10-02T09:12:40Z` | NULL | 1 | NULL | `` |

## Changes

- 2026-10-17: No schema change. A monologue's `manuscript` is its series (one authorlm manuscript holding its monologues as files, `<name>.md`), set by `monologue new --series`; `directory` is no longer written. Replaces one manuscript per monologue (`monologue-<name>`), with no fallback; the live monologues moved by hand

- 2026-10-14: Version 16 (nagarkar/corpuslm#66): `line_speakers` (derived) and `line_speaker_verdicts` (append-only, an owner table): who spoke each line the recorder left unidentified, the model's pick with its confidence and the owner's pick, which always wins

- 2026-10-13: Version 15 (nagarkar/corpuslm#50): `monologues` (master) with `monologue_moments`, `monologue_bodies` and `monologue_runs` (derived): the first artifact, its attached moments and bodies, and every recipe run keyed by its ingredients hash

- 2026-12-26: Version 19 (nagarkar/corpuslm#164): `segments` gains nullable `language`; `english_segments` and `english_segments_fts` (derived) hold the full English transcript of a source not spoken only in English
- 2026-10-21: Version 18 (nagarkar/corpuslm#86): `claims` gains nullable `addressee` and `heard` and the kind `directive` (an instruction or commitment the owner spoke, extracted by the Bee claims prompt by the conversation's form); `directive_verdicts` (append-only, an owner table): the owner's confirm or decline, matched by subject hash so a rebuild never overwrites it; a source's form (`monologue`, `dialogue`, `group`, `media`) lives in `sources.metadata.form` as `{"count", "jev", "label"}`

- 2026-10-19: Version 17 (nagarkar/corpuslm#84): `sources.kind` allows `vimeo` and `file` and `sources.metadata_source` allows `vimeo` and `ffprobe`, for ytlm's Vimeo and file sources; the review and monologue surfaces link a source from its `locator` instead of building a watch URL

- 2026-10-13: Version 14 (nagarkar/corpuslm#49): `bodies_of_work` (master): the references a monologue draws on, standing ones with a perspective sheet in their manuscript's tab, occasional ones without; the history of use

- 2026-10-13: Version 13 (nagarkar/corpuslm#48): `moments` (derived) and `moment_verdicts` (append-only, an owner table): one span of one source with a one-line insight, proposed by a model or imported from the owner's notes, approved or declined by the owner

- 2026-10-13: Version 12 (nagarkar/corpuslm#47): `concepts` and `claim_concepts` (derived) and `concept_verdicts` (append-only, an owner table): the lexicon derived from claims by recurrence, the tags, and the owner's rulings on boundary cases

- 2026-10-13: Version 11 (nagarkar/corpuslm#46): `sources.kind` allows `text`: a manuscript, paper or book imported from a markdown export by `corpuslm text import`, one segment per paragraph, sections by heading kept in the source's metadata for the claim pass

- 2026-10-13: Version 10 (nagarkar/corpuslm#45): `claims` (derived): what each source claims, one short sentence per claim tied to its segments, built by `corpuslm claims build` or imported from ytlm's digests by `corpuslm claims import-digests`; freshness through the source's `artifacts` row for node `claims`

- 2026-10-05: Corpora merge: `Store.merge_corpora` folds corpora into one in a transaction; each folded corpus is kept whole in the target's `metadata.merged_from` (nagarkar/ytlm#21)
- 2026-10-03: Written: the Repository, STRICT/CHECK/FOREIGN KEY, lists as rows, explicit segment column names, derived membership status, history per kind (change log by trigger, append-only decisions), verdict content hashes with lineage, the `runs` table, user_version migrations with a verified backup under `<workspace>/backups/`, and the state-file tables, metalm conformance (#23)
- 2026-10-03: Owner rulings: verdict lookup stays key + span (documented exception); backups keep the newest three, older ones deleted after a verified new backup (#23).
- 2026-10-03: Every whole-file write (state files, `tabs.json`, vault notes, `.env`, the manuscript files and `toc.toml` ytlm writes for authorlm, the Docs write record) goes through `paths.write_atomic`; the `tabs.json` gap is closed, metalm conformance (#23)
- 2026-10-03: Backup retention: the newest three verified backups are kept, older ones ytlm made are deleted after a new one verifies, and the board names them (owner ruling 2026-10-03; `db.BACKUPS_KEPT`), metalm conformance (#23)
- 2026-10-03: `document.py` reaches the database only through `Store`; its allowance in `tests/test_db.py` is removed, metalm conformance (#23)
- 2026-10-03: State-file tables for `<tab>.writer.json` (who wrote a corpus-document result) and the detached-job files under `<workspace>/jobs/`, metalm conformance (#23)
- 2026-10-03: The key + span ruling is dated in the "(Ruled YYYY-MM-DD)" form, metalm conformance (#23)
- 2026-10-03: Code links carry a line anchor; the entity diagram is split in two (video side, corpus side); example rows for `videos`, `review_verdicts` and `runs`, metalm conformance (#23)
- 2026-10-03: Moved from ytlm to corpuslm with `db.py`, `store.py`, `model.py` and `clock.py`; the canonical hash and the verdict subject hash move to `identity.py`; the SQL function `ytlm_subject_sha256` is renamed `corpuslm_subject_sha256` (registered per connection, never stored); the error for a newer database names corpuslm; the JSON state files stay in ytlm's copy of this document (nagarkar/ytlm#50)
- 2026-10-08: Version 3: `video_sources` (a video records the playlists and channels it was found through, dated by the row); `corpus_sources` kept, unused (nagarkar/ytlm#61)
- 2026-10-08: Version 4 (nagarkar/ytlm#50, seam cut 1): `videos` is `sources` with a `kind` (`youtube`, `bee`), `url` is `locator`, every `video_id` is `source_id`, the playlist/channel list is `source_feeds`; `corpus_sources` is gone (a corpus records no feed). Rows in `change_log` written before keep the old table names.
- 2026-10-10: Version 6: `model_suggestions` and `model_suggestion_candidates` (derived): the AI cleanup's top suggestion for every ambiguity, written whenever the AI cleanup artifact is built and by `corpuslm suggestions record`; `corpuslm review accept-suggestions` answers open cards from them
- 2026-10-10: Version 7 (nagarkar/ytlm#21): `feeds` (the tracked playlists and channels) and `source_skips` (videos skipped from a scan, lifted by date, never deleted), both master data; `Store.remove_member` (the removal is logged); `source_feeds.feed_id` is unchanged and still names a feed whether or not it is tracked
- 2026-10-10: Version 8: `cleaned_segments` and `cleaned_segments_fts` (derived): the best (cleaned) transcript of a source whose raw lines stay in `segments`, searched by `beelm search`; ytlm's `segments` and `search` are unchanged

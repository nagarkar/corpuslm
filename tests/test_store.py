"""The Repository (`src/corpuslm/store.py`; PIP-2; docs/design/storage-schema.md;
docs/design/pipeline-and-surfaces.md, "Storage: hybrid SQLite catalog…"
(was D10)). tests/test_db.py holds the blind tests of the schema and the
decision tables; this module covers the Store's own lookups: corpus names
without regard to case or outer spaces, the run locks, and the counts the
status board reads."""

import pytest

from corpuslm import db
from corpuslm.store import Store

VIDEO_ID = "vidAAAAAAA1"


@pytest.fixture
def store(tmp_path):
    database = db.Database(tmp_path / "transcript.sqlite")
    yield Store(database)
    database.close()


def _corpus(store, name):
    return store.add_corpus(
        {
            "name": name,
            "person": "",
            "subject": "",
            "topic": [],
            "perspective": [],
            "auto_ingest": 0,
            "llm_cleanup": 1,
        },
        created_by="cli",
    )


def test_a_corpus_name_is_found_whatever_its_case_and_outer_spaces(store):
    """Fixture class "duplicate": "Dharma" and " dharma " are one corpus
    (docs/design/corpus-model.md)."""
    corpus_id = _corpus(store, "Dharma")
    assert store.corpus_by_name(" dharma ")["id"] == corpus_id
    assert store.corpus_by_name("DHARMA")["id"] == corpus_id
    assert store.corpus_by_name("dharma", exact=True) is None


def test_a_lock_is_taken_refreshed_by_its_holder_and_released_only_by_it(store):
    store.take_lock("run", "h1", acquired_at="t0", expires_at="t1")
    assert store.lock_holder("run") == {"holder": "h1", "expires_at": "t1"}
    assert store.refresh_locks("h1", expires_at="t2") == 1
    assert store.refresh_locks("h2", expires_at="t9") == 0
    store.release_lock("run", "h2")  # not the holder: the lock stays
    assert store.lock_holder("run")["expires_at"] == "t2"
    store.take_lock("run", "h3", acquired_at="t3", expires_at="t4")  # a takeover
    assert store.lock_holder("run")["holder"] == "h3"
    store.release_lock("run", "h3")
    assert store.lock_holder("run") is None


def test_scalar_and_list_updates_preserve_their_fields(store):
    store.add_source(VIDEO_ID, "u", created_by="test")
    source_changes = {"title": "Updated", "tags": ["first", "second"]}
    store.update_source(VIDEO_ID, source_changes, created_by="test")
    source = store.source(VIDEO_ID)
    assert source["title"] == "Updated"
    assert source["tags"] == ["first", "second"]
    assert source_changes == {"title": "Updated", "tags": ["first", "second"]}

    fields = {"name": "Original", "topic": ["first"]}
    corpus_id = store.add_corpus(fields, created_by="test")
    assert store.corpus(corpus_id)["name"] == "Original"
    assert store.corpus(corpus_id)["topic"] == ["first"]
    assert fields == {"name": "Original", "topic": ["first"]}
    changes = {"name": "Renamed", "topic": []}
    store.update_corpus(corpus_id, changes, created_by="test")
    assert store.corpus(corpus_id)["name"] == "Renamed"
    assert store.corpus(corpus_id)["topic"] == []
    assert changes == {"name": "Renamed", "topic": []}


@pytest.mark.parametrize(
    "kind, expected_sources, expected_corpora",
    [
        (None, ["bee:1", VIDEO_ID], ["Bee", "Empty", "Mixed", "YouTube"]),
        ("bee", ["bee:1"], ["Bee", "Empty", "Mixed"]),
        ("youtube", [VIDEO_ID], ["Empty", "Mixed", "YouTube"]),
        (["bee", "youtube"], ["bee:1", VIDEO_ID], ["Bee", "Empty", "Mixed", "YouTube"]),
        ("absent", [], ["Empty"]),
    ],
)
def test_kind_filters_preserve_source_and_corpus_selection(
    store, kind, expected_sources, expected_corpora
):
    for source_id, source_kind in (("bee:1", "bee"), (VIDEO_ID, "youtube")):
        store.add_source(source_id, "u", created_by="test", kind=source_kind)
    corpora = {name: _corpus(store, name) for name in ("Bee", "Empty", "Mixed", "YouTube")}
    for name, source_id in (
        ("Bee", "bee:1"),
        ("Mixed", "bee:1"),
        ("Mixed", VIDEO_ID),
        ("YouTube", VIDEO_ID),
    ):
        store.add_member(corpora[name], source_id, "author", created_by="test")

    assert store.source_ids(kind) == expected_sources
    assert store.corpus_names(kind) == expected_corpora
    assert store.corpus_ids(kind) == [corpora[name] for name in expected_corpora]
    assert store.corpus_count(kind) == len(expected_corpora)


def test_counts_by_an_unknown_column_are_declined(store):
    store.add_source(VIDEO_ID, "u", created_by="cli")
    # a new video is `added` (docs/design/storage-schema.md, table videos)
    assert store.source_counts_by("status") == {"added": 1}
    with pytest.raises(ValueError, match="title"):
        store.source_counts_by("title")


def test_mark_stale_reports_whether_there_was_an_artifact(store):
    store.add_source(VIDEO_ID, "u", created_by="cli")
    assert store.mark_stale(VIDEO_ID, "pass3") is False
    store.record_artifact(
        VIDEO_ID,
        "pass3",
        path="p",
        sha256="a" * 64,
        state="built",
        inputs={},
        provenance={"ambiguities": 3},
        created_by="cli",
    )
    assert store.artifact_health()["built"] == {"pass3": 1}
    assert store.mark_stale(VIDEO_ID, "pass3") is True
    health = store.artifact_health()
    assert health["stale"] == 1 and health["built"] == {} and health["ambiguities"] == 3


def _video(store, source_id):
    store.add_source(source_id, f"https://youtu.be/{source_id}", created_by="cli")


def test_merging_corpora_moves_every_membership_and_keeps_each_folded_corpus_whole(store):
    """`merge_corpora` folds corpora into one in one transaction: memberships
    move (a video already in the target keeps the target's row), each folded
    corpus's row, lists and members are kept under the target's
    `metadata.merged_from` (written to the change log), and the folded rows go."""
    first_corpus, second_corpus, into = (
        _corpus(store, name) for name in ("Physics/A", "Physics/B", "Physics")
    )
    store.update_corpus(first_corpus, {"topic": ["Entropy"], "person": "Ann"})
    for video_id in ("vidAAAAAAA1", "vidAAAAAAA2", "vidAAAAAAA3"):
        _video(store, video_id)
    moved_member = store.add_member(first_corpus, "vidAAAAAAA1", "author", created_by="cli")
    store.add_member(second_corpus, "vidAAAAAAA2", "discovered", created_by="cli")
    store.add_member(second_corpus, "vidAAAAAAA3", "author", created_by="cli")
    store.add_member(into, "vidAAAAAAA3", "author", created_by="cli")
    store.record_artifact(
        first_corpus, "corpus_note", path="n.md", sha256="0" * 64, state="built",
        inputs={}, provenance={}, created_by="cli",
    )  # fmt: skip

    board = store.merge_corpora(into, [first_corpus, second_corpus], created_by="cli")

    assert board == {"moved": 2, "already_members": 1, "removed": ["Physics/A", "Physics/B"]}
    assert store.corpus(first_corpus) is None and store.corpus(second_corpus) is None
    assert store.artifact(first_corpus, "corpus_note") is None
    assert sorted(store.member_source_ids(into)) == ["vidAAAAAAA1", "vidAAAAAAA2", "vidAAAAAAA3"]
    row = store.db.one("SELECT * FROM corpus_members WHERE id = ?", (moved_member,))
    assert row["corpus_id"] == into and row["reason"] == "author"
    assert db.loads(row["metadata"], {})["merged_from"] == first_corpus
    kept = db.loads(store.corpus(into)["metadata"], {})["merged_from"]
    assert [corpus["name"] for corpus in kept] == ["Physics/A", "Physics/B"]
    assert kept[0]["topic"] == ["Entropy"]
    assert kept[0]["person"] == "Ann" and kept[0]["id"] == first_corpus
    assert [member["source_id"] for member in kept[1]["members"]] == ["vidAAAAAAA2", "vidAAAAAAA3"]
    assert kept[1]["members"][0]["reason"] == "discovered"
    logged = [change["column_name"] for change in store.changes_of("corpora", into)]
    assert "metadata" in logged


def test_a_corpus_is_not_merged_into_itself(store):
    corpus = _corpus(store, "A")
    with pytest.raises(ValueError, match="into itself"):
        store.merge_corpora(corpus, [corpus], created_by="cli")
    assert store.corpus(corpus) is not None


def test_dropping_a_videos_transcript_rows_empties_its_segments_index_and_named_artifacts(store):
    """The derived state of one video goes whole (ytlm `video drop-transcript`):
    its segments and their FTS5 rows (the segments_ad trigger), and the
    artifact rows of the nodes named; another video's rows and the nodes not
    named are left alone."""
    other = "vidBBBBBBB2"
    for video_id in (VIDEO_ID, other):
        store.add_source(video_id, "u", created_by="cli")
        store.replace_segments(
            video_id, [{"idx": 0, "t0": 0.0, "t1": 1.0, "text": "namaste dharma"}]
        )
        for node in ("metadata", "captions", "pass3"):
            store.record_artifact(
                video_id, node, path=f"videos/{video_id}/{node}", sha256="a" * 64, state="built",
                inputs={}, provenance={}, created_by="cli",
            )  # fmt: skip
    assert store.segment_count(VIDEO_ID) == 1 and store.segment_count() == 2
    assert [artifact["node"] for artifact in store.artifacts_of(VIDEO_ID)] == [
        "captions",
        "metadata",
        "pass3",
    ]

    assert store.delete_segments(VIDEO_ID) == 1
    assert store.delete_artifacts(VIDEO_ID, ["captions", "pass3", "srt"]) == 2

    assert store.segment_count(VIDEO_ID) == 0 and store.segment_count(other) == 1
    assert [hit["source_id"] for hit in store.search("dharma", corpus_id=None, limit=5)] == [other]
    assert [artifact["node"] for artifact in store.artifacts_of(VIDEO_ID)] == ["metadata"]
    assert len(store.artifacts_of(other)) == 3


@pytest.mark.parametrize("skip_count", [0, 1, 4])
def test_remove_feed_batches_skip_deletion(store, monkeypatch, skip_count):
    for feed_id in ("removed", "retained"):
        store.add_feed(feed_id, "playlist", feed_id, created_by="test")
    _video(store, VIDEO_ID)
    store.update_source(VIDEO_ID, {"feeds": ["removed", "retained"]}, created_by="test")
    for index in range(skip_count):
        source_id = f"vid{index:08d}"
        _video(store, source_id)
        store.skip_source(source_id, "not needed", feed_id="removed", created_by="test")
        if index == 0:
            store.lift_skip(source_id)
    for source_id, feed_id in (("vidBBBBBBB2", "retained"), ("vidCCCCCCC3", None)):
        _video(store, source_id)
        store.skip_source(source_id, "keep this skip", feed_id=feed_id, created_by="test")
    before = [dict(row) for row in store.db.all("SELECT * FROM source_skips")]
    removed = [row for row in before if row["feed_id"] == "removed"]
    retained = [row for row in before if row["feed_id"] != "removed"]
    statements = []
    execute = store.db.execute

    def counted_execute(sql, *args, **kwargs):
        statements.append(sql)
        return execute(sql, *args, **kwargs)

    monkeypatch.setattr(store.db, "execute", counted_execute)
    assert store.remove_feed("removed", created_by="remover") == {
        "sources_unstamped": 1,
        "skips_removed": skip_count,
    }
    assert sum(sql.startswith("DELETE FROM source_skips ") for sql in statements) == 1
    remaining = [dict(row) for row in store.db.all("SELECT * FROM source_skips")]
    assert sorted(remaining, key=lambda row: row["id"]) == sorted(
        retained, key=lambda row: row["id"]
    )
    assert store.feed("removed") is None
    assert store.feed("retained") is not None
    assert store.source(VIDEO_ID)["feeds"] == ["retained"]
    for row in removed:
        assert store.source(row["source_id"]) is not None
        deletions = store.db.all(
            "SELECT * FROM change_log WHERE table_name = ? AND row_id = ? "
            "AND column_name = 'row' AND new_value IS NULL",
            ("source_skips", row["id"]),
        )
        assert len(deletions) == 1
        change = deletions[0]
        assert change["created_by"] == "remover"
        assert change["row_version"] == row["version"]
        old = db.loads(change["old_value"], {})
        assert old["added_at"] == row["created_at"]
        assert old["added_by"] == row["created_by"]
        for column in ("source_id", "feed_id", "title", "reason", "skipped_at", "lifted_at"):
            assert old[column] == row[column]

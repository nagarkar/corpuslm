"""The language of each segment and the full English transcript (schema 19). Synthetic text."""

from __future__ import annotations

import sqlite3

import pytest

from corpuslm import db, transcript
from corpuslm.model import Segment
from corpuslm.store import Store

SPOKEN = [
    {"idx": 0, "t0": 0.0, "t1": 4.0, "speaker": "", "text": "भट्ठी गरम है", "language": "hi"},
    {"idx": 1, "t0": 4.0, "t1": 9.0, "speaker": "", "text": "the glaze cracked", "language": "en"},
    {"idx": 2, "t0": 9.0, "t1": 12.0, "speaker": "", "text": "कल फिर", "language": "hi"},
]
ENGLISH = [
    {**SPOKEN[0], "text": "the kiln is hot"},
    SPOKEN[1],
    {**SPOKEN[2], "text": "again tomorrow"},
]


@pytest.fixture
def store(tmp_path):
    database = db.Database(tmp_path / "transcript.sqlite")
    repository = Store(database)
    for source in ("mixedvideo1", "plainvideo1"):
        repository.add_source(source, f"https://x/{source}", created_by="test", kind="youtube")
    repository.replace_segments("mixedvideo1", SPOKEN)
    repository.replace_segments(
        "plainvideo1", [{"idx": 0, "t0": 0.0, "t1": 2.0, "text": "a kiln in the yard"}]
    )
    yield repository
    database.close()


def test_a_segment_keeps_its_language_and_an_unknown_one_says_nothing(store):
    assert [line["language"] for line in store.segments("mixedvideo1")] == ["hi", "en", "hi"]
    assert "language" not in store.segments("plainvideo1")[0]


def test_an_english_search_finds_words_spoken_in_another_language_and_says_so(store):
    store.replace_english_segments("mixedvideo1", ENGLISH)
    hits = {hit["source_id"]: hit for hit in store.search("kiln", corpus_id=None, limit=5)}
    assert set(hits) == {"mixedvideo1", "plainvideo1"}
    assert hits["mixedvideo1"]["translated_from"] == "hi"
    assert hits["mixedvideo1"]["start_seconds"] == 0.0
    assert hits["plainvideo1"]["translated_from"] is None


def test_words_spoken_in_english_are_one_hit_and_not_a_translation(store):
    store.replace_english_segments("mixedvideo1", ENGLISH)
    (hit,) = store.search("glaze", corpus_id=None, limit=5)
    assert (hit["position"], hit["translated_from"]) == (1, None)


def test_the_words_as_spoken_are_still_found(store):
    store.replace_english_segments("mixedvideo1", ENGLISH)
    (hit,) = store.search("गरम", corpus_id=None, limit=5)
    assert (hit["position"], hit["translated_from"]) == (0, None)


def test_an_ignored_source_is_not_found_in_either(store):
    store.replace_english_segments("mixedvideo1", ENGLISH)
    store.update_source("mixedvideo1", {"status": "ignored"}, created_by="test")
    assert store.search("glaze OR tomorrow", corpus_id=None, limit=5) == []


@pytest.mark.parametrize("wrong", [ENGLISH[:2], [{**ENGLISH[0], "t0": 1.0}, *ENGLISH[1:]]])
def test_english_lines_that_do_not_pair_with_the_spoken_ones_change_nothing(store, wrong):
    store.replace_english_segments("mixedvideo1", ENGLISH)
    with pytest.raises(ValueError, match="do not match"):
        store.replace_english_segments("mixedvideo1", wrong)
    assert [line["text"] for line in store.english_segments("mixedvideo1")] == [
        line["text"] for line in ENGLISH
    ]


def test_new_spoken_lines_or_none_take_the_old_english_ones_with_them(store):
    store.replace_english_segments("mixedvideo1", ENGLISH)
    store.replace_segments("mixedvideo1", SPOKEN[:1])
    assert store.english_segments("mixedvideo1") == []
    assert store.search("tomorrow", corpus_id=None, limit=5) == []
    store.replace_english_segments("mixedvideo1", ENGLISH[:1])
    assert store.delete_segments("mixedvideo1") == 1
    assert store.english_segments("mixedvideo1") == []


def test_a_small_limit_gives_the_best_of_a_larger_one(store):
    lines = [
        {"idx": i, "t0": float(i), "t1": i + 1.0, "text": "kiln " * (i + 1), "language": "en"}
        for i in range(6)
    ]
    store.replace_segments("mixedvideo1", lines)
    store.replace_english_segments("mixedvideo1", [{**x, "text": x["text"] + "x"} for x in lines])
    every = store.search("kiln", corpus_id=None, limit=50)
    assert len(every) == 7
    for limit in range(1, 7):
        assert store.search("kiln", corpus_id=None, limit=limit) == every[:limit]


def test_an_empty_list_removes_them_and_their_index(store):
    store.replace_english_segments("mixedvideo1", ENGLISH)
    store.replace_english_segments("mixedvideo1", [])
    assert store.english_segments("mixedvideo1") == []
    assert store.search("tomorrow", corpus_id=None, limit=5) == []


def test_the_transcript_document_carries_the_language():
    document = transcript.from_segments(
        "mixedvideo1",
        [Segment(0, 4, "भट्ठी", "hi"), Segment(4, 9, "glaze")],
        {"language": "hi", "generated": True, "fetcher": "whisper"},
        "ytlm.transcript/1",
    )
    assert document["segments"][0]["language"] == "hi"
    assert "language" not in document["segments"][1]
    assert transcript.loads(transcript.dumps(document)) == document


def test_a_version_18_database_gains_both_and_keeps_its_rows(tmp_path):
    path = tmp_path / "transcript.sqlite"
    first = db.Database(path)
    repository = Store(first)
    repository.add_source("plainvideo1", "https://x/p", created_by="test", kind="youtube")
    repository.replace_segments("plainvideo1", [{**line, "language": None} for line in SPOKEN])
    first.close()
    connection = sqlite3.connect(path)
    for statement in (
        "DROP TABLE english_segments_fts",
        "DROP TABLE english_segments",
        "ALTER TABLE segments RENAME TO old_segments",
        "CREATE TABLE segments (rowid INTEGER PRIMARY KEY, source_id TEXT NOT NULL REFERENCES "
        "sources(id), position INTEGER NOT NULL CHECK (position >= 0), start_seconds REAL NOT "
        "NULL CHECK (start_seconds >= 0), end_seconds REAL NOT NULL CHECK (end_seconds >= "
        "start_seconds), speaker TEXT NOT NULL DEFAULT '', text TEXT NOT NULL, UNIQUE "
        "(source_id, position)) STRICT",
        "INSERT INTO segments SELECT rowid, source_id, position, start_seconds, end_seconds, "
        "speaker, text FROM old_segments",
        "DROP TABLE old_segments",
        "PRAGMA user_version = 18",
    ):
        connection.execute(statement)
    connection.commit()
    connection.close()
    opened = db.Database(path)
    try:
        assert opened.migration["from"] == 18 and opened.migration["to"] == db.USER_VERSION == 19
        assert opened.migration["backup"].endswith("-before-v19.sqlite")
        assert opened.one("PRAGMA integrity_check")[0] == "ok"
        store = Store(opened)
        assert [line["text"] for line in store.segments("plainvideo1")] == [
            line["text"] for line in SPOKEN
        ]
        assert all("language" not in line for line in store.segments("plainvideo1"))
        store.replace_english_segments("plainvideo1", ENGLISH)
        assert store.search("tomorrow", corpus_id=None, limit=5)
    finally:
        opened.close()

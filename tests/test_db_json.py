"""Stored JSON decoding through the existing corpuslm.db interface."""

import pytest

from corpuslm import db


def test_missing_json_returns_the_supplied_default():
    default = object()
    assert db.loads(None, default) is default


@pytest.mark.parametrize(
    "value, expected",
    [
        ("null", None),
        ("false", False),
        ("0", 0),
        ("[]", []),
        ("{}", {}),
        ('"hello"', "hello"),
        ('{"items": [1, null]}', {"items": [1, None]}),
    ],
)
def test_valid_json_does_not_use_the_default(value, expected):
    assert db.loads(value, object()) == expected


@pytest.mark.parametrize("value", ["", "{bad", "x" * 100, 42])
def test_corrupt_json_raises_the_public_exception(value):
    with pytest.raises(db.CorruptValue, match="stored JSON does not parse") as caught:
        db.loads(value, object())
    assert caught.value.__cause__ is not None
    assert str(caught.value).endswith(repr(str(value)[:80]))

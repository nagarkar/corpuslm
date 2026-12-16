"""Moments parser requirements, defaults and option restrictions."""

import pytest

from corpuslm import cli


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (["import", "notes"], {"folder": "notes", "dry_run": False}),
        (["import", "notes", "--dry-run"], {"folder": "notes", "dry_run": True}),
        (["list"], {"state": None, "source": None}),
        (["list", "--state", "approved"], {"state": "approved"}),
        (["list", "--state", "proposed"], {"state": "proposed"}),
        (["list", "--state", "declined", "--source", "bee:1"],
         {"state": "declined", "source": "bee:1"}),
        (["verdict", "mom-1", "--approve"], {"moment": "mom-1", "ruling": "approved"}),
        (["verdict", "mom-1", "--decline"], {"moment": "mom-1", "ruling": "declined"}),
    ],
)
def test_moments_parser_options(command, expected):
    parser = cli.build_parser()
    with pytest.raises(SystemExit) as stopped:
        parser.parse_args(["moments", *command])
    assert stopped.value.code == 1
    parsed = parser.parse_args(["moments", *command, "--config", "review.toml"])
    assert (parsed.verb, parsed.moments_verb) == ("moments", command[0])
    assert parsed.config == "review.toml"
    for field, value in expected.items():
        assert getattr(parsed, field) == value


@pytest.mark.parametrize(
    "command",
    [
        ["import"],
        ["verdict", "--approve"],
        ["verdict", "mom-1"],
        ["verdict", "mom-1", "--approve", "--decline"],
        ["list", "--state", "unknown"],
        ["list", "--dry-run"],
        ["status", "--dry-run"],
        ["verdict", "mom-1", "--approve", "--dry-run"],
    ],
)
def test_moments_parser_rejects_invalid_options(command):
    with pytest.raises(SystemExit) as stopped:
        cli.build_parser().parse_args(["moments", *command, "--config", "review.toml"])
    assert stopped.value.code == 1

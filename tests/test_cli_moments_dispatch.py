"""Moments command routing preserves arguments, reports and exit codes."""

from pathlib import Path

import pytest

from corpuslm import cli


@pytest.mark.parametrize(
    ("command", "handler_name", "fields"),
    [
        (["import", "notes", "--dry-run"], "moments_import_board", ("folder", "dry_run")),
        (
            [
                "propose",
                "--kind", "bee",
                "--source", "bee:1",
                "--source", "bee:2",
                "--dry-run",
                "--corpus", "Mixed",
            ],
            "moments_propose_board",
            ("kind", "source", "dry_run", "corpus"),
        ),
        (
            ["status", "--kind", "bee", "--corpus", "Mixed"],
            "moments_status_board",
            ("kind", "corpus"),
        ),
        (["list", "--source", "bee:1"], "moments_list_board", ("state", "source")),
        (["verdict", "mom-1", "--approve"], "moments_verdict_board", ("moment", "ruling")),
    ],
)
@pytest.mark.parametrize("ok", [True, False])
@pytest.mark.parametrize("as_json", [True, False])
def test_moments_dispatch_preserves_arguments_and_results(
    command, handler_name, fields, ok, as_json, monkeypatch
):
    arguments = ["moments", *command, "--config", "review.toml"]
    namespace = cli.build_parser().parse_args(arguments)
    settings = object()
    board = {"verb": "moments " + command[0], "ok": ok}
    calls = []
    printed = []

    def handler(name):
        def record(*args):
            calls.append((name, args))
            return board

        return record

    for name in (
        "moments_import_board",
        "moments_propose_board",
        "moments_status_board",
        "moments_list_board",
        "moments_verdict_board",
    ):
        monkeypatch.setattr(cli, name, handler(name))
    monkeypatch.setattr(cli, "load", lambda path: settings)
    monkeypatch.setattr(cli, "_print", lambda result, flag: printed.append((result, flag)))
    flags = ["--json"] if as_json else []
    assert cli.main([*arguments, *flags]) == (0 if ok else 1)
    expected_args = (settings,) + tuple(
        Path(namespace.folder) if field == "folder" else getattr(namespace, field)
        for field in fields
    )
    assert calls == [(handler_name, expected_args)]
    assert printed == [(board, as_json)]

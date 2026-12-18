"""Claims command routing preserves arguments, reports and exit codes."""

import pytest

from corpuslm import cli


@pytest.mark.parametrize(
    ("command", "handler_name", "fields"),
    [
        (
            [
                "build",
                "--kind",
                "bee",
                "--source",
                "bee:1",
                "--source",
                "bee:2",
                "--dry-run",
                "--corpus",
                "Mixed",
            ],
            "claims_build_board",
            ("kind", "source", "dry_run", "corpus"),
        ),
        (
            ["status", "--kind", "bee", "--corpus", "Mixed"],
            "claims_status_board",
            ("kind", "corpus"),
        ),
        (["import-digests"], "claims_import_board", ("dry_run",)),
    ],
)
@pytest.mark.parametrize("ok", [True, False])
@pytest.mark.parametrize("as_json", [True, False])
def test_claims_dispatch_preserves_arguments_and_results(
    command, handler_name, fields, ok, as_json, monkeypatch
):
    arguments = ["claims", *command, "--config", "review.toml"]
    namespace = cli.build_parser().parse_args(arguments)
    settings = object()
    board = {"verb": "claims " + command[0], "ok": ok}
    calls = []
    printed = []

    def handler(name):
        def record(*args):
            calls.append((name, args))
            return board

        return record

    for name in ("claims_build_board", "claims_status_board", "claims_import_board"):
        monkeypatch.setattr(cli, name, handler(name))
    monkeypatch.setattr(cli, "load", lambda path: settings)
    monkeypatch.setattr(cli, "_print", lambda result, flag: printed.append((result, flag)))
    flags = ["--json"] if as_json else []
    assert cli.main([*arguments, *flags]) == (0 if ok else 1)
    expected_args = (settings, *(getattr(namespace, field) for field in fields))
    assert calls == [(handler_name, expected_args)]
    assert printed == [(board, as_json)]

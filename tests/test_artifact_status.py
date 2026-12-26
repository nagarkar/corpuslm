"""Concept and moment status retain the same freshness rules and result types."""

import json
from unittest.mock import Mock

import pytest

from corpuslm import concepts, moments
from corpuslm.store import Store


@pytest.mark.parametrize("module", [concepts, moments])
@pytest.mark.parametrize(
    "state, recorded, expected",
    [
        ("built", {"model": "m", "prompt": "p"}, ("current", "")),
        ("built", {"model": "m", "prompt": "p", "old": 1}, ("current", "")),
        ("failed", {"model": "m", "prompt": "p"}, ("stale", "state failed")),
        ("stale", {"model": "m", "prompt": "p"}, ("stale", "state stale")),
        ("built", {"model": "m"}, ("stale", "prompt changed")),
        ("built", {}, ("stale", "model changed, prompt changed")),
        ("failed", {}, ("stale", "model changed, prompt changed")),
    ],
)
def test_status_preserves_freshness_rules(module, state, recorded, expected, monkeypatch):
    store = Mock(spec=Store)
    store.claim_count.return_value = 1
    store.artifact.return_value = {"state": state, "inputs": json.dumps(recorded)}
    current = Mock(return_value={"prompt": "p", "model": "m"})
    monkeypatch.setattr(module, "inputs", current)
    config = {}

    result = module.status(store, config, ["bee:1"])

    assert result == [module.SourceStatus("bee:1", *expected)]
    store.artifact.assert_called_once_with("bee:1", module.NODE)
    current.assert_called_once_with(store, "bee:1", config)


@pytest.mark.parametrize("module", [concepts, moments])
@pytest.mark.parametrize("count, expected", [(0, "no_claims"), (1, "none")])
def test_status_skips_input_loading_without_claims_or_artifact(
    module, count, expected, monkeypatch
):
    store = Mock(spec=Store)
    store.claim_count.return_value = count
    store.artifact.return_value = None
    current = Mock(side_effect=AssertionError("inputs must not be loaded"))
    monkeypatch.setattr(module, "inputs", current)

    assert module.status(store, {}, ["bee:1"]) == [module.SourceStatus("bee:1", expected, "")]
    current.assert_not_called()
    if count == 0:
        store.artifact.assert_not_called()
    else:
        store.artifact.assert_called_once_with("bee:1", module.NODE)

"""Run the empty workspace's rendered script with Node and a minimal browser surface."""

from __future__ import annotations

import shutil
import subprocess

import pytest
from review_kinds import BEE_KIND

from corpuslm import db, review_page


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node")
def test_an_empty_workspace_renders_without_connecting_to_answer_storage(tmp_path):
    database = db.Database(tmp_path / "transcript.sqlite")
    try:
        data = review_page.workspace_data_by_kind(
            database,
            {"bee": review_page.KindSetup(BEE_KIND, tmp_path / "sources")},
        )
    finally:
        database.close()
    assert data["corpora"] == []
    html = review_page.render(data)
    script = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const html = require('node:fs').readFileSync(0, 'utf8');
const elements = new Map();
function element(id) {
  if (!elements.has(id)) elements.set(id, {
    textContent: '', innerHTML: '', children: [], listeners: {},
    addEventListener(name, callback) { this.listeners[name] = callback; },
    insertAdjacentHTML(position, value) { this.innerHTML += value; },
    setAttribute() {},
  });
  return elements.get(id);
}
element('data').textContent = html.match(
  /<script type="application\/json" id="data">([\s\S]*?)<\/script>/
)[1];
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
let requests = 0;
vm.runInNewContext(script, {
  document: {
    getElementById: element,
    querySelector: selector => element(selector.slice(1)),
  },
  window: {},
  location: {hash: ''},
  localStorage: {getItem: () => null, setItem() {}},
  fetch() { requests++; throw new Error('unexpected storage request'); },
});
assert.equal(element('count').textContent, '0 to do · 0 cards');
assert.ok(element('cards').innerHTML.includes('Nothing to do here.'));
assert.equal(element('status').textContent, 'No review corpora available.');
assert.equal(requests, 0);
// Searching the empty page must remain usable after initialization.
element('q').listeners.search({target: {value: 'kiln'}});
assert.ok(element('cards').innerHTML.includes('No card here matches the search.'));
"""
    process = subprocess.run(
        ["node", "-e", script],
        input=html,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert process.returncode == 0, process.stderr

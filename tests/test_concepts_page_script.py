"""Concept verdict controls keep the displayed ruling consistent with completed saves."""

import shutil
import subprocess

import pytest

from corpuslm import concepts_page


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node")
def test_delayed_concept_responses_cannot_display_a_superseded_verdict():
    script = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const source = require('node:fs').readFileSync(0, 'utf8');
const requests = [];
let stored = '';
let outcome = 'success';
const buttons = ['in', 'out'].map(value => ({
  disabled: false,
  attributes: {'data-v': value, 'aria-pressed': 'false'},
  getAttribute(name) { return this.attributes[name]; },
  setAttribute(name, value) { this.attributes[name] = value; },
  closest() { return row; },
  addEventListener(name, callback) { this.listener = callback; },
  // Native button clicks are suppressed while the button is disabled.
  click() { if (!this.disabled) this.listener(); },
}));
const row = {getAttribute: () => 'beat', querySelectorAll: () => buttons};
const saved = {textContent: '', classList: {add() {}, remove() {}, toggle() {}}};
const status = {};
vm.runInNewContext(source, {
  document: {
    getElementById: id => id === 'saved' ? saved : status,
    querySelectorAll: selector => selector === 'article[data-key] button' ? buttons : [row],
  },
  setTimeout() {},
  fetch(url, options) {
    assert.equal(url, '/api/review');
    const body = JSON.parse(options.body);
    assert.equal(body.method, 'concept_verdict');
    assert.equal(body.params.key, 'beat');
    // The server commits before its response reaches the browser.
    if (outcome === 'success') stored = body.params.verdict;
    return new Promise((resolve, reject) => {
      requests.push({resolve, reject, verdict: body.params.verdict, outcome});
    });
  },
});
const tick = () => new Promise(resolve => setImmediate(resolve));
function respond(request) {
  if (request.outcome === 'network') {
    request.reject(new TypeError('Failed to fetch'));
  } else {
    request.resolve({
      ok: request.outcome === 'success',
      json: () => Promise.resolve(request.outcome === 'success'
        ? {result: {key: 'beat', verdict: request.verdict}} : {error: 'rejected'}),
    });
  }
}
const displayed = () => buttons.find(b => b.getAttribute('aria-pressed') === 'true')
  .getAttribute('data-v');
(async () => {
  buttons[0].click();
  buttons[1].click();
  // Deliver any overlapping responses backwards: the older response arrives last.
  for (const request of requests.slice().reverse()) {
    respond(request);
    await tick();
  }
  assert.equal(displayed(), stored, 'the displayed ruling must match the saved ruling');
  assert.equal(saved.textContent, 'Saved: ' + stored);
  assert.equal(requests.length, 1, 'one row must have only one pending save');
  assert.ok(buttons.every(b => !b.disabled));

  buttons[1].click();
  respond(requests[requests.length - 1]);
  await tick();
  assert.equal(stored, 'out');
  assert.equal(displayed(), 'out');

  for (outcome of ['http', 'network']) {
    buttons[0].click();
    assert.ok(buttons.every(b => b.disabled));
    respond(requests[requests.length - 1]);
    await tick();
    assert.ok(buttons.every(b => !b.disabled), 'failed saves must remain retryable');
    assert.equal(displayed(), 'out');
    assert.ok(saved.textContent.startsWith('Not saved:'));
  }
  outcome = 'success';
  buttons[0].click();
  respond(requests[requests.length - 1]);
  await tick();
  assert.equal(stored, 'in');
  assert.equal(displayed(), 'in');
  assert.ok(buttons.every(b => !b.disabled));
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    process = subprocess.run(
        ["node", "-e", script],
        input=concepts_page._SCRIPT,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert process.returncode == 0, process.stderr

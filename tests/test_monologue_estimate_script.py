"""The monologue estimate remains retryable after a failed browser request."""

import shutil
import subprocess

import pytest

from corpuslm import monologue_page


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node")
def test_a_failed_estimate_request_can_be_retried():
    script = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const source = require('node:fs').readFileSync(0, 'utf8');
const unhandled = [];
process.on('unhandledRejection', error => unhandled.push(error));
const elements = {
  saved: {}, fresh: {checked: false},
  estimate: {textContent: ''}, run: {hidden: true},
};
const button = {disabled: false, getAttribute: () => 'estimate'};
let click;
let requests = 0;
vm.runInNewContext(source, {
  document: {
    body: {getAttribute: () => 'walk'},
    getElementById: id => elements[id],
    querySelectorAll: () => [],
    addEventListener: (name, callback) => { click = callback; },
  },
  fetch: (url, options) => {
    requests++;
    assert.equal(JSON.parse(options.body).method, 'monologue_estimate');
    if (requests === 1) return Promise.reject(new TypeError('Failed to fetch'));
    return Promise.resolve({
      ok: true,
      json: () => Promise.resolve({result: {stored_run: true}}),
    });
  },
});
const tick = () => new Promise(resolve => setImmediate(resolve));
(async () => {
  click({target: {closest: () => button}});
  assert.equal(button.disabled, true);
  await tick();
  assert.equal(button.disabled, false, 'a failed estimate must remain retryable');
  assert.equal(elements.estimate.textContent,
    'Estimate failed: request did not complete. Try again.');
  assert.equal(elements.run.hidden, true);
  assert.equal(unhandled.length, 0);
  click({target: {closest: () => button}});
  await tick();
  assert.equal(requests, 2);
  assert.equal(button.disabled, false);
  assert.equal(elements.run.hidden, false);
  assert.equal(elements.estimate.textContent,
    'A run for these ingredients exists: running would send nothing.');
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    process = subprocess.run(
        ["node", "-e", script],
        input=monologue_page._SCRIPT,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert process.returncode == 0, process.stderr

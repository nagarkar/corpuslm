"""Teleprompter pause controls with a deterministic browser frame scheduler."""

import json
import re
import shutil
import subprocess

import pytest

from corpuslm import teleprompter_page


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node")
@pytest.mark.parametrize("stop", ["body", "top"])
def test_resuming_before_a_pending_frame_does_not_scroll_through_the_pause(stop):
    page = teleprompter_page.render("walk", "Walk", "A script paragraph.")
    script = re.search(r"<script>(.*?)</script>", page, re.S)
    assert script is not None
    probe = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const input = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const elements = {};
for (const id of ['body', 'rate', 'faster', 'slower', 'top']) {
  elements[id] = {
    listeners: {},
    addEventListener(type, callback) { this.listeners[type] = callback; }
  };
}
const frames = new Map();
let next = 0;
const window = {scrollY: 0, scrollTo(x, y) { this.scrollY = y; }};
vm.runInNewContext(input.script, {
  window,
  document: {
    body: elements.body,
    getElementById(id) { return elements[id]; },
    addEventListener() {}
  },
  requestAnimationFrame(callback) {
    const id = ++next;
    frames.set(id, callback);
    return id;
  },
  cancelAnimationFrame(id) { frames.delete(id); }
});
function frame(time) {
  const callbacks = [...frames.values()];
  frames.clear();
  for (const callback of callbacks) callback(time);
}
function click(id) {
  elements[id].listeners.click({target: {tagName: 'MAIN'}, stopPropagation() {}});
}
click('body');
frame(0);
frame(1000);
assert.equal(window.scrollY, 40);
click(input.stop);
const paused = input.stop === 'top' ? 0 : 40;
assert.equal(window.scrollY, paused);
assert.ok(elements.rate.textContent.startsWith('paused '));
// Rendering is suspended: the queued frame has not run when the user resumes.
click('body');
frame(6000);
assert.equal(window.scrollY, paused, 'resuming must not count time spent paused');
assert.equal(frames.size, 1, 'resuming must leave only one animation loop');
frame(7000);
assert.equal(window.scrollY, paused + 40);
"""
    process = subprocess.run(
        ["node", "-e", probe],
        input=json.dumps({"script": script.group(1), "stop": stop}),
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert process.returncode == 0, process.stderr

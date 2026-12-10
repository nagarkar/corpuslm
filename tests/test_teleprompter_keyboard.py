"""The teleprompter's Space shortcut leaves native button activation available."""

import shutil
import subprocess

import pytest

from corpuslm import teleprompter_page


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node")
def test_space_on_a_button_does_not_cancel_activation_or_toggle_scrolling():
    script = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const source = require('node:fs').readFileSync(0, 'utf8');
const elements = {rate: {textContent: ''}};
for (const id of ['faster', 'slower', 'top']) {
  elements[id] = {tagName: 'BUTTON', addEventListener() {}};
}
const body = {tagName: 'BODY', addEventListener() {}};
let keydown;
let frames = 0;
vm.runInNewContext(source, {
  document: {
    body,
    getElementById: id => elements[id],
    addEventListener: (name, callback) => {
      if (name === 'keydown') keydown = callback;
    },
  },
  window: {scrollY: 0, scrollTo() {}},
  requestAnimationFrame: () => ++frames,
});
function space(target) {
  const event = {
    code: 'Space', target, defaultPrevented: false,
    preventDefault() { this.defaultPrevented = true; },
  };
  keydown(event);
  return event.defaultPrevented;
}
assert.equal(space(body), true);
assert.equal(elements.rate.textContent, 'scrolling 1.0x');
assert.equal(frames, 1);
for (const id of ['faster', 'slower', 'top']) {
  assert.equal(space(elements[id]), false, id + ': allow native Space activation');
  assert.equal(elements.rate.textContent, 'scrolling 1.0x');
  assert.equal(frames, 1);
}
assert.equal(space(body), true);
assert.equal(elements.rate.textContent, 'paused 1.0x');
"""
    page = teleprompter_page.render("walk", "Walk", "One paragraph.")
    source = page.split("<script>", 1)[1].split("</script>", 1)[0]
    process = subprocess.run(
        ["node", "-e", script],
        input=source,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert process.returncode == 0, process.stderr

"""Opening a moment's speaker picker preserves the existing attribution."""

import json
import shutil
import subprocess

import pytest

from corpuslm import moments_page


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node")
@pytest.mark.parametrize(
    ("pick", "shown"),
    [("Mia", "Mia"), ("Teo", "Teo"), ("media", "Media"), ("", "Unknown")],
)
def test_picker_preserves_the_speaker_even_when_removed_from_choices(pick, shown):
    script = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const input = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
function element() {
  return {
    children: [],
    appendChild(child) { this.children.push(child); },
    addEventListener() {},
  };
}
const who = element();
who.textContent = input.shown;
const attributes = {'data-pick': input.pick, 'data-shown': input.shown};
const row = {
  getAttribute: name => attributes[name],
  querySelector: () => who,
};
let toggle;
const fold = {
  open: true,
  built: null,
  getAttribute() { return this.built; },
  setAttribute(name, value) { this.built = value; },
  querySelectorAll: () => [row],
  addEventListener(name, callback) { toggle = callback; },
};
const choices = [['Ana', 'Ana'], ['Teo', 'Teo'], ['media', 'Media']];
vm.runInNewContext(input.source, {
  document: {
    getElementById: id => id === 'choices'
      ? {textContent: JSON.stringify(choices)} : {},
    createElement: () => element(),
    querySelectorAll: selector => selector === 'details.lines' ? [fold] : [],
  },
  fetch() { assert.fail('opening a picker must not save an attribution'); },
});
toggle();
assert.equal(who.children.length, 1);
const options = who.children[0].children;
assert.equal(options.filter(option => option.value === input.pick).length, 1,
  'the picker must contain the existing selection exactly once');
// A single-select displays its selected option, or its first option by default.
const selected = options.find(option => option.selected) || options[0];
assert.equal(selected.value, input.pick);
assert.equal(selected.textContent, input.shown);
for (const [value] of choices) {
  assert.equal(options.filter(option => option.value === value).length, 1);
}
toggle();
assert.equal(who.children.length, 1, 'reopening must not rebuild the picker');
"""
    process = subprocess.run(
        ["node", "-e", script],
        input=json.dumps({"source": moments_page._SCRIPT, "pick": pick, "shown": shown}),
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert process.returncode == 0, process.stderr

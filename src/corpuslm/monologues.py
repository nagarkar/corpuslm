"""Monologues: the first artifact, a script made from a set of moments by a recipe, inside the
perspective of the bodies of work it draws on.

A monologue is a named set of moments (by source and span) and bodies of work, with a brief. A
RECIPE is a versioned prompt (`monologue`, corpuslm.prompts) that turns the moments, the
standing bodies' perspective sheets and the occasional bodies' claims into a script. A run's
INGREDIENTS are everything the output should reflect: the recipe prompt's hash, the model, the
moment set with each moment's insight and claims, and each body with its sheet version (standing)
or its claims build key (occasional). The ingredients hash keys `monologue_runs`: the same
ingredients return the stored run and spend nothing (nagarkar/corpuslm#50, milestone "Artifacts:
monologues").

A monologue belongs to a SERIES: an authorlm manuscript (`SpiritualHindu`) that holds its
monologues as files, `<name>.md` each, so they share one style guide, one Doc and one concept graph
(owner, 2026-10-17, replacing one manuscript per monologue). `new` names the series; a series
authorlm does not have yet is registered then, its folder `<claims workspace>/monologues/<series>`.
A series authorlm has is found through authorlm, wherever its folder is, never by listing folders.
The series' `about.md` tab is code-owned and rebuilt whole from the database on every run, one
section per monologue of the series: its brief, moments, bodies and runs. The database is the
system of record; the tab is the view.

The PRIOR is passed unhashed: the settled text of the monologue's file, with the owner's edits, as
a style and shape guide, with a note of what changed in the ingredients since the last run; the
recipe keeps the prior's voice, structure and phrasing where the new ingredients do not require
otherwise and makes no gratuitous change. `--fresh` drops the prior for one run. Each run
rewrites that one file whole through the document store, and the run row keeps both the prior it
was given and its output, so the history is the runs table, not the Doc (owner, 2026-10-13: an
earlier version's comments are irrelevant once a new one exists). Comments on the tab go through
authorlm's comment workflow and never trigger a run. `status` names what changed since the latest
run.

Never imports: cli, clikit. Reads the database only through `Store`; reaches the Doc only
through `corpuslm.document`.

Decisions:
- Nothing regenerates when a run for the same ingredients exists. Enforced by:
  tests/test_monologues.py::test_the_same_ingredients_return_the_stored_run_and_spend_nothing.
- The prior output, with the owner's edits, is a style and shape guide passed unhashed: new
  sections are allowed when the sheet or prompt calls for them, gratuitous changes to look and
  feel are not. (owner)
- Comments on a monologue Doc go through authorlm's comment workflow and never trigger a run.
  (owner)
- A monologue retells generically: no family names. (owner)
- A series manuscript holds its monologues as files; there is no manuscript per monologue and no
  fallback to one. Enforced by:
  tests/test_monologues.py::test_new_writes_the_monologue_as_a_file_of_its_series. (owner,
  2026-10-17)

Terms:
- **monologue**: a named set of moments and bodies of work with a brief, a row of `monologues`,
  whose runs are scripts; one file, `<name>.md`, of its series.
- **series**: the authorlm manuscript a monologue lives in (stored as the monologue's
  `manuscript`), e.g. `SpiritualHindu`; one per podcast or theme.
- **recipe**: the versioned prompt that turns ingredients into a script (here `monologue`).
- **ingredients**: what a run's output reflects, hashed: recipe, model, moments with their
  claims, what was said over the moments' stretches, bodies with their sheet version and
  vocabulary or claims key.
- **prior**: the monologue file's settled text, the style guide for the next run; not
  hashed.
- **run**: one execution of the recipe, a row of `monologue_runs` holding the prior it was given
  and its output; the monologue's file shows the latest.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from llmlm import llm

from . import bodies as bodies_module
from . import document, prompts
from . import moments as moments_module
from .identity import canonical_sha256
from .store import Store

STAGE = "monologue"
ABOUT = "about.md"  # the series' code-owned tab
DEFAULT_MINUTES = 4
WORDS_PER_MINUTE = 150
EXCERPT_CHARS = 9000  # of one stretch of what was said, shown to the model
GAP_SECONDS = 120  # moments of one source this close are shown as one stretch
REFERENCE_CLAIMS = 40  # per occasional body
OMIT_OPEN, OMIT_CLOSE = bodies_module.OMIT_OPEN, bodies_module.OMIT_CLOSE


def prompt() -> prompts.Prompt:
    return prompts.load("monologue")


def settings(config: dict) -> dict:
    section = config.get("monologue") or {}
    if not section.get("model"):
        raise llm.NotConfigured("[monologue].model is missing from the settings file")
    return {"model": str(section["model"]), "minutes": int(section.get("minutes", DEFAULT_MINUTES))}


def slug(name: str) -> str:
    made = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    if not made:
        raise ValueError(f"the name {name!r} leaves no letters or digits")
    return made


# ---- the monologue -------------------------------------------------------------------------


def file_of(row: dict) -> str:
    """The monologue's file in its series."""
    return f"{row['name']}.md"


def series_name(series: str) -> str:
    """The series' manuscript name as given (`SpiritualHindu`): authorlm names are not slugs."""
    made = " ".join(series.split())
    if not made or "/" in made or made.startswith("."):
        raise ValueError(f"{series!r} is not a series name")
    return made


def create(
    store: Store,
    doc: document.DocumentStore,
    name: str,
    *,
    series: str,
    workspace: Path | None,
    title: str = "",
    brief: str = "",
    created_by: str,
) -> dict:
    """Name a monologue and write it as a new file of its series, registering the series with
    authorlm when it has none of that name (its folder under `workspace`/monologues)."""
    name, series = slug(name), series_name(series)
    if f"{name}.md" == ABOUT:
        raise ValueError(f"{name!r} is the series' about tab; choose another name")
    if store.monologue(name):
        raise ValueError(f"a monologue named {name!r} exists")
    found = doc.find(series)
    if found is None:
        if workspace is None:
            raise ValueError(
                f"authorlm has no series {series!r}, and without the [claims] workspace there "
                "is nowhere to make it"
            )
        folder = Path(workspace) / "monologues" / series
        folder.mkdir(parents=True, exist_ok=True)
        found = doc.ensure(series, folder, series) | {"path": str(folder)}
    file = f"{name}.md"
    tabs = {tab["file"] for tab in doc.read(series)["tabs"]}
    doc.add_tab(series, file, title or name, before=ABOUT if ABOUT in tabs else None)
    made = store.add_monologue(
        name, title=title, brief=brief, manuscript=series, created_by=created_by
    )
    return {
        "id": made,
        "name": name,
        "series": series,
        "file": file,
        "path": str(Path(found["path"]) / file),
        "series_created": "created" in found and bool(found["created"]),
    }


def _monologue(store: Store, name: str) -> dict:
    row = store.monologue(slug(name))
    if row is None:
        raise KeyError(f"no monologue named {name!r}")
    return row


def attach(
    store: Store, name: str, *, moment_id: str | None = None, body: str | None = None
) -> dict:
    row = _monologue(store, name)
    if (moment_id is None) == (body is None):
        raise ValueError("attach one moment (--moment) or one body of work (--body)")
    if moment_id is not None:
        moment = store.moment(moment_id)
        if moment is None:
            raise KeyError(f"no moment {moment_id!r}")
        verdict = store.current_moment_verdicts(moment["source_id"]).get(moment["subject_sha256"])
        if moments_module.state_of(verdict) != "approved":
            raise ValueError(f"moment {moment_id!r} is not approved; approve it first")
        added = store.attach_moment(row["id"], moment["source_id"], moment["subject_sha256"])
        return {"monologue": row["name"], "moment": moment_id, "attached": added}
    found = store.body(body or "")
    if found is None:
        raise KeyError(f"no body of work named {body!r}")
    added = store.attach_body(row["id"], found["id"])
    return {"monologue": row["name"], "body": found["name"], "attached": added}


def detach(
    store: Store, name: str, *, moment_id: str | None = None, body: str | None = None
) -> dict:
    row = _monologue(store, name)
    if moment_id is not None:
        moment = store.moment(moment_id)
        if moment is None:
            raise KeyError(f"no moment {moment_id!r}")
        gone = store.detach_moment(row["id"], moment["source_id"], moment["subject_sha256"])
        return {"monologue": row["name"], "moment": moment_id, "detached": gone}
    found = store.body(body or "")
    if found is None:
        raise KeyError(f"no body of work named {body!r}")
    return {
        "monologue": row["name"],
        "body": found["name"],
        "detached": store.detach_body(row["id"], found["id"]),
    }


# ---- the ingredients ------------------------------------------------------------------------


def _moment_claims(store: Store, moment: dict) -> list[str]:
    return [claim["text"] for claim in store.moment_claims(moment)]


def _sheet_text(doc: document.DocumentStore, body: dict) -> str:
    """The sheet tab's settled text without its wrapper lines; '' when there is none."""
    if not body["manuscript"]:
        return ""
    try:
        tabs = {tab["file"]: tab for tab in doc.read(body["manuscript"])["tabs"]}
    except document.DocumentUnavailable:
        return ""
    tab = tabs.get(bodies_module.SHEET_FILE)
    if tab is None:
        return ""
    blocks = [
        block
        for block in bodies_module.without_vocabulary(document.paragraphs(tab["settled"]))
        if block not in (OMIT_OPEN, OMIT_CLOSE) and not block.startswith("# ")
    ]
    return "\n\n".join(blocks)


def ingredients(store: Store, doc: document.DocumentStore, name: str, config: dict) -> dict:
    """Everything the output should reflect, as hashed. Reads each standing body's sheet so its
    version is current."""
    row = _monologue(store, name)
    found = settings(config)
    moments = [
        {
            "source": moment["source_id"],
            "subject": moment["subject_sha256"],
            "insight": moment["insight"],
            "claims": _moment_claims(store, moment),
        }
        for moment in store.monologue_moments(row["id"])
    ]
    bodies = []
    for body in store.monologue_bodies(row["id"]):
        if body["kind"] == "standing":
            version = (
                bodies_module.status(store, doc, body["name"])["version"]
                if body["manuscript"]
                else ""
            )
            bodies.append(
                {
                    "name": body["name"],
                    "kind": "standing",
                    "sheet": version,
                    "vocabulary": canonical_sha256(
                        bodies_module.vocabulary_lines(store, config, body)
                    ),
                }
            )
        else:
            source_ids = bodies_module.source_ids_of(store, body)
            keys = [
                (store.artifact(source_id, "claims") or {}).get("sha256", "")
                for source_id in source_ids
            ]
            bodies.append({"name": body["name"], "kind": "occasional", "claims": keys})
    said = [
        canonical_sha256([source_id, first, last, _excerpt(store, source_id, first, last)])
        for source_id, first, last in stretches(store, store.monologue_moments(row["id"]))
    ]
    return {
        "recipe": {"id": prompt().id, "version": prompt().version, "sha256": prompt().sha256},
        "said": said,
        "model": found["model"],
        "minutes": found["minutes"],
        "brief": row["brief"],
        "moments": moments,
        "bodies": bodies,
    }


def ingredients_sha256(record: dict) -> str:
    return canonical_sha256(record)


def changes_between(old: dict, new: dict) -> list[str]:
    """What differs, named for the owner and the recipe."""
    out = []
    if old.get("recipe", {}).get("sha256") != new["recipe"]["sha256"]:
        out.append(
            f"recipe {old.get('recipe', {}).get('version', '?')} to {new['recipe']['version']}"
        )
    for key in ("model", "minutes", "brief"):
        if old.get(key) != new[key]:
            out.append(f"{key} changed")
    old_moments = {(m["source"], m["subject"]): m for m in old.get("moments", [])}
    new_moments = {(m["source"], m["subject"]): m for m in new["moments"]}
    added = len(set(new_moments) - set(old_moments))
    removed = len(set(old_moments) - set(new_moments))
    reclaimed = sum(
        1 for key in set(new_moments) & set(old_moments) if new_moments[key] != old_moments[key]
    )
    if added:
        out.append(f"{added} moment(s) added")
    if removed:
        out.append(f"{removed} moment(s) removed")
    if reclaimed:
        out.append(f"{reclaimed} moment(s) changed")
    old_bodies = {b["name"]: b for b in old.get("bodies", [])}
    new_bodies = {b["name"]: b for b in new["bodies"]}
    for body_name in sorted(set(new_bodies) - set(old_bodies)):
        out.append(f"body {body_name} attached")
    for body_name in sorted(set(old_bodies) - set(new_bodies)):
        out.append(f"body {body_name} detached")
    for body_name in sorted(set(old_bodies) & set(new_bodies)):
        if old_bodies[body_name] != new_bodies[body_name]:
            out.append(f"body {body_name} changed (its sheet or claims)")
    return out


@dataclass(frozen=True, slots=True)
class Status:
    name: str
    runs: int
    state: str  # current | stale | none
    changes: list[str]


def status(store: Store, doc: document.DocumentStore, name: str, config: dict) -> Status:
    row = _monologue(store, name)
    runs = store.monologue_runs(row["id"])
    current = ingredients(store, doc, name, config)
    if not runs:
        return Status(row["name"], 0, "none", [])
    latest = runs[-1]
    if latest["ingredients_sha256"] == ingredients_sha256(current):
        return Status(row["name"], len(runs), "current", [])
    return Status(
        row["name"], len(runs), "stale", changes_between(json.loads(latest["ingredients"]), current)
    )


# ---- the materials and the run -------------------------------------------------------------


def _excerpt(store: Store, source_id: str, first: int, last: int) -> str:
    segments = store.best_segments(source_id)
    lines = [
        (f"{s['speaker']}: " if s.get("speaker") else "") + s["text"]
        for s in segments
        if first <= s["idx"] <= last
    ]
    text = "\n".join(lines)
    return text if len(text) <= EXCERPT_CHARS else text[:EXCERPT_CHARS] + " ..."


def stretches(store: Store, moments: list[dict]) -> list[tuple[str, int, int]]:
    """(source, first, last) of what was said, one per run of attached moments of one source
    whose gaps are at most GAP_SECONDS: a story the moment pass cut in two is shown whole, with
    the part between the moments."""
    out: list[list] = []
    for moment in sorted(moments, key=lambda m: (m["source_id"], m["first_position"])):
        times = {s["idx"]: s["t0"] for s in store.best_segments(moment["source_id"])}
        if out and out[-1][0] == moment["source_id"]:
            gap = (times.get(moment["first_position"]) or 0) - (times.get(out[-1][2]) or 0)
            if gap <= GAP_SECONDS:
                out[-1][2] = max(out[-1][2], moment["last_position"])
                continue
        out.append([moment["source_id"], moment["first_position"], moment["last_position"]])
    return [(source, first, last) for source, first, last in out]


def _variables(
    store: Store,
    doc: document.DocumentStore,
    row: dict,
    record: dict,
    prior: str,
    changes: list[str],
    config: dict,
) -> dict:
    sheets = []
    for body in store.monologue_bodies(row["id"]):
        if body["kind"] != "standing":
            continue
        text = _sheet_text(doc, body)
        vocabulary = bodies_module.vocabulary_lines(store, config, body)
        sheets.append(
            f"PERSPECTIVE SHEET OF {body['name'].upper()}"
            + (f" (the owner's note: {body['note']})" if body["note"] else "")
            + ":\n"
            + (text or "(no sheet yet)")
            + (
                "\nITS VOCABULARY (use a term only where it fits what was said):\n"
                + "\n".join(vocabulary)
                if vocabulary
                else ""
            )
        )
    moments = []
    for number, moment in enumerate(store.monologue_moments(row["id"]), 1):
        concepts = ", ".join(store.moment_concept_keys(moment)) or "none tagged"
        claims = "\n".join(f"  - {text}" for text in _moment_claims(store, moment)) or "  (none)"
        moments.append(
            f"MOMENT {number}: {moment['insight']}\n  concepts: {concepts}\n  claims:\n{claims}"
        )
    said = [
        f"WHAT WAS SAID ({source_id}, lines {first} to {last}; speaker names come from a "
        "recorder and a model and may be wrong; 'Unknown' is often the owner):\n"
        + _excerpt(store, source_id, first, last)
        for source_id, first, last in stretches(store, store.monologue_moments(row["id"]))
    ]
    references = []
    for body in store.monologue_bodies(row["id"]):
        if body["kind"] != "occasional":
            continue
        texts = [
            claim["text"]
            for source_id in bodies_module.source_ids_of(store, body)
            for claim in store.claims(source_id)
        ][:REFERENCE_CLAIMS]
        references.append(f"{body['name']}:\n" + "\n".join(f"- {t}" for t in texts))
    if prior:
        prior_block = (
            "THE PRIOR SCRIPT (the owner's settled text; keep its voice, structure, length and "
            "phrasing wherever the ingredients do not require otherwise; add, remove or reshape "
            "sections only where they do; make no gratuitous change to its look and feel). What "
            "changed since it was written: "
            + ("; ".join(changes) or "nothing named")
            + "\n"
            + prior
        )
    else:
        prior_block = "THE PRIOR SCRIPT: no prior output; write from the ingredients."
    return {
        "minutes": str(record["minutes"]),
        "words": str(record["minutes"] * WORDS_PER_MINUTE),
        "sheets": "\n\n".join(sheets) or "PERSPECTIVE SHEET: none attached.",
        "brief": row["brief"] or "(none)",
        "moments": "\n\n".join(moments + said) or "(none attached)",
        "references": "\n\n".join(references) or "(none)",
        "prior": prior_block,
    }


def _script_tab(doc: document.DocumentStore, row: dict) -> dict | None:
    """The monologue's tab in its series as the Doc has it; None when there is none."""
    try:
        tabs = {tab["file"]: tab for tab in doc.read(row["manuscript"])["tabs"]}
    except document.DocumentUnavailable:
        return None
    return tabs.get(file_of(row))


def _latest_script(doc: document.DocumentStore, row: dict) -> tuple[str, str]:
    """(file, settled text) of the monologue's file; ('', '') when its text is only a heading
    (as `new` leaves it) or the file is missing."""
    tab = _script_tab(doc, row)
    if tab is None or not _prior_text(tab["settled"]):
        return "", ""
    return file_of(row), tab["settled"]


def _prior_text(settled: str) -> str:
    return "\n\n".join(
        block for block in document.paragraphs(settled) if not block.startswith("# ")
    )


@dataclass(frozen=True, slots=True)
class Estimate:
    moments: int
    bodies: int
    tokens_in: int
    tokens_out: int
    usd: float | None
    model: str
    stored: bool  # a run for these ingredients exists: nothing would be sent


def estimate(
    store: Store, client: llm.Client, doc: document.DocumentStore, name: str, *, fresh: bool = False
) -> Estimate:
    row = _monologue(store, name)
    record = ingredients(store, doc, name, client.config)
    found = settings(client.config)
    if store.monologue_run_by_ingredients(row["id"], ingredients_sha256(record)):
        return Estimate(
            len(record["moments"]), len(record["bodies"]), 0, 0, 0.0, found["model"], True
        )
    runs = store.monologue_runs(row["id"])
    _, settled = _latest_script(doc, row)
    prior = "" if fresh else _prior_text(settled)
    changes = changes_between(json.loads(runs[-1]["ingredients"]), record) if runs else []
    variables = _variables(store, doc, row, record, prior, changes, client.config)
    tokens_in = max(1, len(prompt().render(variables)) // 4 + 1)
    tokens_out = record["minutes"] * WORDS_PER_MINUTE * 2
    return Estimate(
        len(record["moments"]),
        len(record["bodies"]),
        tokens_in,
        tokens_out,
        llm.price_usd(found["model"], tokens_in, tokens_out),
        found["model"],
        False,
    )


def run(
    store: Store,
    client: llm.Client,
    doc: document.DocumentStore,
    name: str,
    *,
    fresh: bool = False,
    created_by: str,
) -> dict:
    """Run the recipe unless a run for these ingredients exists; rewrite the monologue's file of
    its series and the series' about tab. Returns counts and the Doc's URL."""
    row = _monologue(store, name)
    record = ingredients(store, doc, name, client.config)
    key = ingredients_sha256(record)
    stored = store.monologue_run_by_ingredients(row["id"], key)
    if stored is not None:
        return {
            "monologue": row["name"],
            "run": stored["number"],
            "unchanged": True,
            "tab": stored["tab"],
            "cost_usd": 0.0,
            "note": "unchanged ingredients: the stored run stands; nothing was sent",
        }
    if not record["moments"]:
        raise ValueError(f"{row['name']} has no approved moments attached")
    runs = store.monologue_runs(row["id"])
    prior_file, settled = _latest_script(doc, row)
    prior = "" if fresh else _prior_text(settled)
    changes = changes_between(json.loads(runs[-1]["ingredients"]), record) if runs else []
    reply = client.complete(
        STAGE,
        prompt(),
        _variables(store, doc, row, record, prior, changes, client.config),
        tag=f"{row['name']}-{key[:12]}",
    )
    paragraphs = [" ".join(text.split()) for text in reply.parsed["paragraphs"] if text.strip()]
    output = "\n\n".join(paragraphs)
    title = " ".join(reply.parsed["title"].split())
    number = len(runs) + 1
    tab = file_of(row)
    manuscript = row["manuscript"]
    made = doc.find(manuscript)
    if made is None:
        raise ValueError(f"authorlm has no series {manuscript!r}, which {row['name']} names")
    if not row["title"]:
        store.update_monologue(row["name"], {"title": title})
    tabs = {tab["file"] for tab in doc.read(manuscript)["tabs"]}
    doc.add_tab(manuscript, tab, title, before=ABOUT if ABOUT in tabs else None)
    # the one tab is rewritten whole: the owner's edits live on as the prior this run was
    # given (kept on the run row) and nowhere else
    doc.write_tab(manuscript, tab, f"# Script v{number}: {title}\n\n{output}\n")
    run_id = store.add_monologue_run(
        row["id"],
        {
            "ingredients_sha256": key,
            "ingredients": json.dumps(record, sort_keys=True),
            "recipe": prompt().id,
            "recipe_sha256": prompt().sha256,
            "model": record["model"],
            "prior_run_id": runs[-1]["id"] if (runs and not fresh) else "",
            "fresh": int(fresh),
            "title": title,
            "prior": prior,
            "output": output,
            "tab": tab,
            "tokens_in": reply.tokens_in,
            "tokens_out": reply.tokens_out,
            "cost_usd": round(reply.cost_usd or 0.0, 6),
        },
        created_by=created_by,
    )
    if ABOUT not in tabs:
        doc.add_tab(manuscript, ABOUT, "About this series")
    doc.write_tab(manuscript, ABOUT, about_text(store, manuscript))
    for body in store.monologue_bodies(row["id"]):
        store.update_body(
            body["name"], {"last_used_at": store.monologue_runs(row["id"])[-1]["created_at"]}
        )
    return {
        "monologue": row["name"],
        "run": number,
        "run_id": run_id,
        "unchanged": False,
        "fresh": fresh,
        "prior": prior_file,
        "changes": changes,
        "tab": tab,
        "paragraphs": len(paragraphs),
        "words": len(output.split()),
        "url": made["url"],
        "cached": reply.cached,
        "cost_usd": round(reply.cost_usd or 0.0, 6),
    }


def script_text(doc: document.DocumentStore, row: dict) -> tuple[str, str, int]:
    """(file, settled script text without its heading, open revisions) of the monologue's file;
    ('', '', 0) before a run wrote it."""
    file, settled = _latest_script(doc, row)
    if not file:
        return "", "", 0
    tab = _script_tab(doc, row) or {"open": []}
    return file, _prior_text(settled), len(tab["open"])


def export(store: Store, doc: document.DocumentStore, name: str, to: Path | None = None) -> dict:
    """Write the monologue file's settled text as plain text, headed by the monologue's id, title
    and series so podlm can record where an episode came from (nagarkar/podlm#33). The default
    path is beside the file in the series' folder, as authorlm has it registered. Returns the
    path and counts; open revisions are reported, and the settled text is what is exported."""
    row = _monologue(store, name)
    file, text, open_revisions = script_text(doc, row)
    if not file:
        raise ValueError(f"{row['name']} has no script yet; run it first")
    if to is None:
        found = doc.find(row["manuscript"])
        if found is None:
            raise ValueError(f"authorlm has no series {row['manuscript']!r}")
        to = Path(found["path"]) / f"{row['name']}.teleprompter.txt"
    path = Path(to)
    header = (
        f"monologue: {row['id']}\nname: {row['name']}\ntitle: {row['title']}\n"
        f"series: {row['manuscript']}\nfile: {file}\n\n"
    )
    from .files import write_atomic

    write_atomic(path, header + text + "\n")
    return {
        "monologue": row["name"],
        "series": row["manuscript"],
        "path": str(path),
        "tab": file,
        "words": len(text.split()),
        "open_revisions": open_revisions,
        "note": "the Doc has open revisions; the settled text was exported"
        if open_revisions
        else "",
    }


# ---- what to attach next (the new-monologue page, nagarkar/corpuslm#51) --------------------

CANDIDATE_MOMENTS = 20
CANDIDATE_SOURCES = 10
_STOP = frozenset(
    "the and that with this from what when where which about have been were they them "
    "their there these those into over under some more most very just like also than then".split()
)


def brief_words(brief: str) -> list[str]:
    """The words of the brief worth matching: four letters or more, not stop words, unique."""
    words = re.findall(r"[a-z][a-z'-]{3,}", brief.lower())
    return list(dict.fromkeys(word for word in words if word not in _STOP))


SEARCH_RESULTS = 40


def _matches(words: list[str], fields: list[str]) -> bool:
    text = " ".join(field.lower() for field in fields if field)
    return all(word in text for word in words)


def search(store: Store, name: str, kind: str, query: str) -> dict:
    """Search everything, not just the shortlist, for the monologue page: `moments` (every moment
    not declined and not attached, by its insight, its source's title and its concepts) or
    `videos` (every YouTube source not attached, by title, channel, the people in it and its
    description). Every word of the query must appear. Reads only."""
    row = _monologue(store, name)
    words = [word for word in query.lower().split() if word]
    if not words:
        return {"kind": kind, "items": []}
    items: list[dict] = []
    if kind == "moments":
        attached = {
            (m["source_id"], m["subject_sha256"]) for m in store.monologue_moments(row["id"])
        }
        verdicts = store.current_moment_verdicts()
        titles: dict[str, dict] = {}
        for moment in store.moments():
            if (moment["source_id"], moment["subject_sha256"]) in attached:
                continue
            state = moments_module.state_of(verdicts.get(moment["subject_sha256"]))
            if state == "declined":
                continue
            source = titles.setdefault(moment["source_id"], store.source(moment["source_id"]) or {})
            if source.get("status") == "ignored":
                continue
            keys = store.moment_concept_keys(moment)
            if not _matches(words, [moment["insight"], source.get("title") or "", *keys]):
                continue
            items.append(
                {
                    "id": moment["id"], "source_id": moment["source_id"],
                    "title": source.get("title") or "",
                    "date": (source.get("published_at") or "")[:10],
                    "insight": moment["insight"], "concepts": keys, "shared_concepts": [],
                    "brief_words": [], "state": state,
                }
            )  # fmt: skip
        items.sort(key=lambda m: (m["state"] != "approved", m["date"]), reverse=False)
    elif kind == "videos":
        attached_sources = {
            body["source_id"] for body in store.monologue_bodies(row["id"]) if body["source_id"]
        }
        for source_id in store.source_ids("youtube", include_ignored=False):
            if source_id in attached_sources:
                continue
            source = store.source(source_id) or {}
            people = [person.get("name", "") for person in source.get("people") or []]
            fields = [
                source.get("title") or "", source.get("channel_title") or "",
                *people, source.get("description") or "",
            ]  # fmt: skip
            if not _matches(words, fields):
                continue
            items.append(
                {
                    "source_id": source_id, "title": source.get("title") or "",
                    "locator": source.get("locator") or "",
                    "date": (source.get("published_at") or "")[:10],
                    "channel": source.get("channel_title") or "", "people": people,
                    "shared_concepts": [], "full_text": False,
                }
            )  # fmt: skip
        items.sort(key=lambda s: s["date"], reverse=True)
    else:
        raise ValueError("kind is moments or videos")
    return {"kind": kind, "items": items[:SEARCH_RESULTS], "found": len(items)}


def candidates(store: Store, name: str, config: dict | None = None) -> dict:
    """What a monologue could draw on next: approved moments not yet attached, ranked by the
    concepts they share with the attached ones and by the brief's words; bodies of work from
    history, most used first; YouTube sources whose claims share those concepts or whose
    transcript matches the brief. Reads only; the owner chooses on the page."""
    row = _monologue(store, name)
    attached_moments = store.monologue_moments(row["id"])
    attached_keys = {(m["source_id"], m["subject_sha256"]) for m in attached_moments}
    attached_concepts: dict[str, int] = {}
    for moment in attached_moments:
        for key in store.moment_concept_keys(moment):
            attached_concepts[key] = attached_concepts.get(key, 0) + 1
    words = brief_words(row["brief"])
    verdicts = store.current_moment_verdicts()
    moments = []
    for moment in store.moments():
        if (moment["source_id"], moment["subject_sha256"]) in attached_keys:
            continue
        if moments_module.state_of(verdicts.get(moment["subject_sha256"])) != "approved":
            continue
        keys = store.moment_concept_keys(moment)
        shared = [key for key in keys if key in attached_concepts]
        matched = [word for word in words if word in moment["insight"].lower()]
        source = store.source(moment["source_id"]) or {}
        if source.get("status") == "ignored":
            continue
        moments.append(
            {
                "id": moment["id"],
                "source_id": moment["source_id"],
                "title": source.get("title") or "",
                "date": (source.get("published_at") or "")[:10],
                "insight": moment["insight"],
                "concepts": keys,
                "shared_concepts": shared,
                "brief_words": matched,
                "score": 2 * len(shared) + len(matched),
            }
        )
    moments.sort(key=lambda m: (-m["score"], m["date"], m["source_id"]), reverse=False)
    if not any(m["score"] for m in moments):
        moments.sort(key=lambda m: m["date"], reverse=True)  # nothing matches: the most recent
    attached_bodies = {body["id"] for body in store.monologue_bodies(row["id"])}
    attached_sources = {
        body["source_id"] for body in store.monologue_bodies(row["id"]) if body["source_id"]
    }
    uses = store.body_use_counts()
    bodies = [
        {
            "name": body["name"],
            "kind": body["kind"],
            "used": uses.get(body["id"], 0),
            "last_used_at": body["last_used_at"][:10],
            "sheet": bool(body["sheet_sha256"]),
            "reason": f"used {uses.get(body['id'], 0)} time(s)"
            if uses.get(body["id"])
            else "never used yet",
        }
        for body in store.bodies()
        if body["id"] not in attached_bodies
    ]
    bodies.sort(key=lambda b: (-b["used"], b["kind"] != "standing", b["name"]))
    sources: dict[str, dict] = {}
    if attached_concepts:
        for hit in store.sources_sharing_concepts(list(attached_concepts), kind="youtube"):
            if hit["source_id"] in attached_sources:
                continue
            sources[hit["source_id"]] = {
                "source_id": hit["source_id"],
                "title": hit["title"],
                "date": (hit["published_at"] or "")[:10],
                "shared_concepts": hit["concepts"],
                "full_text": False,
                "score": 2 * len(hit["concepts"]),
            }
    if words:
        query = " OR ".join(f'"{word}"' for word in words[:8])
        try:
            hits = store.search(query, corpus_id=None, limit=40, kind="youtube")
        except Exception:  # noqa: BLE001 - FTS5 syntax: the brief is free text
            hits = []
        for hit in hits:
            if hit["source_id"] in attached_sources:
                continue
            entry = sources.setdefault(
                hit["source_id"],
                {
                    "source_id": hit["source_id"],
                    "title": hit["title"],
                    "date": (store.source(hit["source_id"]) or {}).get("published_at", "")[:10],
                    "shared_concepts": [],
                    "full_text": False,
                    "score": 0,
                },
            )
            if not entry["full_text"]:
                entry["full_text"] = True
                entry["score"] += 1
    ranked = sorted(sources.values(), key=lambda s: (-s["score"], s["title"]))[:CANDIDATE_SOURCES]
    for entry in ranked:
        source = store.source(entry["source_id"]) or {}
        entry["locator"] = source.get("locator") or ""
        entry["channel"] = source.get("channel_title") or ""
        entry["people"] = [person.get("name", "") for person in source.get("people") or []]
    return {
        "name": row["name"],
        "title": row["title"],
        "brief": row["brief"],
        "attached_moments": [
            {
                "id": m["id"],
                "source_id": m["source_id"],
                "insight": m["insight"],
                "concepts": store.moment_concept_keys(m),
            }
            for m in attached_moments
        ],
        "attached_bodies": [
            {"name": b["name"], "kind": b["kind"]} for b in store.monologue_bodies(row["id"])
        ],
        "moments": moments[:CANDIDATE_MOMENTS],
        "bodies": bodies,
        "sources": ranked,
        "concepts": sorted(attached_concepts, key=lambda k: -attached_concepts[k]),
    }


def attach_source(store: Store, name: str, source_id: str, *, created_by: str) -> dict:
    """Attach one source as an occasional body of work, making the body `source:<id>` when
    it does not exist yet."""
    row = store.source(source_id)
    if row is None:
        raise KeyError(f"unknown source {source_id!r}")
    body_name = f"source:{source_id}"
    if store.body(body_name) is None:
        bodies_module.add(
            store,
            body_name,
            source_id=source_id,
            note=row.get("title") or "",
            created_by=created_by,
        )
    return attach(store, name, body=body_name)


def about_text(store: Store, series: str) -> str:
    """The series' code-owned about tab: for each of its monologues, in name order, what it is
    made of and its runs."""
    lines = ["# About this series", "", OMIT_OPEN]
    members = sorted(
        (row for row in store.monologues() if row["manuscript"] == series),
        key=lambda row: row["name"],
    )
    for row in members:
        lines += ["", f"## {row['name']} ({file_of(row)})"]
        if row["title"]:
            lines.append(f"Working title: {row['title']}")
        if row["brief"]:
            lines.append(f"Brief: {row['brief']}")
        lines += ["", "### Moments"]
        for moment in store.monologue_moments(row["id"]):
            lines.append(f"- {moment['source_id']} segments {moment['first_position']} to "
                         f"{moment['last_position']}: {moment['insight']}")  # fmt: skip
        lines += ["", "### Bodies of work"]
        for body in store.monologue_bodies(row["id"]):
            lines.append(f"- {body['name']} ({body['kind']})")
        lines += ["", "### Runs"]
        for run_row in store.monologue_runs(row["id"]):
            lines.append(
                f"- v{run_row['number']} on {run_row['created_at'][:10]}: {run_row['title']} "
                f"({run_row['model']}, ingredients {run_row['ingredients_sha256'][:12]})"
            )
    lines += ["", OMIT_CLOSE, ""]
    return "\n".join(lines)


def listing(store: Store, doc: document.DocumentStore, config: dict | None) -> list[dict]:
    out = []
    for row in store.monologues():
        runs = store.monologue_runs(row["id"])
        entry = {
            "name": row["name"],
            "series": row["manuscript"],
            "title": row["title"],
            "state": row["state"],
            "moments": len(store.monologue_moments(row["id"])),
            "bodies": [body["name"] for body in store.monologue_bodies(row["id"])],
            "runs": len(runs),
        }
        if config is not None:
            try:
                standing = status(store, doc, row["name"], config)
                entry["ingredients"] = standing.state
                entry["changes"] = standing.changes
            except llm.NotConfigured:
                pass
        out.append(entry)
    return out


__all__ = [
    "Estimate",
    "Status",
    "about_text",
    "attach",
    "attach_source",
    "brief_words",
    "candidates",
    "search",
    "changes_between",
    "create",
    "detach",
    "estimate",
    "export",
    "file_of",
    "ingredients",
    "ingredients_sha256",
    "listing",
    "run",
    "script_text",
    "series_name",
    "settings",
    "slug",
    "status",
]

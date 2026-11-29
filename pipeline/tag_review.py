#!/usr/bin/env python3
"""Review the tags in posts that are not in the tag list, one batch of names at a time.

Plan: pipeline/docs/todos/2026-11-28-pre-0910-tag-cleanup.md. Each batch gets three
independent rounds: a reviewer agent run by hand (pipeline/docs/tag-review-guide.md),
the pipeline's model, and the final decision by hand. The model runs only after the
reviewer agent is done, so neither round can see the other:

    .venv/bin/python pipeline/tag_review.py export 1 --size 100
        # the reviewer agent fills agent_decision / agent_reason in the .agent.tsv
    .venv/bin/python pipeline/tag_review.py propose 1
    .venv/bin/python pipeline/tag_review.py merge 1
        # decide in the review table (.tsv)

Batch NN lives in pipeline/docs/todos/ as YYYY-MM-DD-offlist-tag-review-NN.json (the
batch's inputs, later the model's decisions), .agent.tsv (for the reviewer agent) and
.tsv (the review table). propose needs ARXIV_UPDATE_KEY, ARXIV_UPDATE_API and
ARXIV_UPDATE_MODEL, like arxiv_daily.py.
"""

from __future__ import annotations

import argparse
import html
import json
import logging
import os
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import arxiv_daily
from arxiv_daily import OUTPUT_TZ, tag_dedupe_key
from consolidate_tags import DEFAULT_POSTS_DIR, DEFAULT_TAGS_PATH, SITE_ROOT

DEFAULT_TODOS_DIR = SITE_ROOT / "pipeline" / "docs" / "todos"
# Sections 4 and 5 of the guide (decisions and criteria) go into the model's prompt
# verbatim, so both rounds judge by the same text.
DEFAULT_GUIDE = SITE_ROOT / "pipeline" / "docs" / "tag-review-guide.md"
MERGE_REVIEW = "2026-11-27-tag-merge-review.tsv"
PRUNE_REVIEW = "2026-11-28-tag-prune-review.tsv"
DECISIONS_NAME = "tag_decisions.json"
BATCH_GLOB = "*-offlist-tag-review-{n:02d}.json"
# Names per model call; the prompt also carries the whole tag list.
PROPOSE_CHUNK = 10
# Times a name with an invalid decision is asked again before it is kept as invalid.
REPAIR_ROUNDS = 2
EXAMPLES = 3
# The model sees up to this many of a name's papers (the reviewer agent can grep for
# all of them), so it can judge which share of them a target fits.
MODEL_PAPERS = 40

INPUT_COLUMNS = [
    "tag", "uses", "cs_ai", "cs_ar", "first_used", "last_used", "prior",
    *[f"example_{i}" for i in range(1, EXAMPLES + 1)],
]
AGENT_COLUMNS = [*INPUT_COLUMNS, "agent_decision", "agent_reason"]
# Decision columns first: the example columns are long.
REVIEW_COLUMNS = [
    "tag", "uses", "cs_ai", "cs_ar", "status", "model_decision", "agent_decision", "suggestion",
    "decision", "notes", "model_reason", "agent_reason", "prior", "first_used", "last_used",
    *[f"example_{i}" for i in range(1, EXAMPLES + 1)],
]

_H3_RE = re.compile(r'^<h3 id="[^"]*">\[\d+\]\s*(.*?)</h3>\s*$')
_ARXIV_RE = re.compile(r"^- \*\*arXiv\*\*: \[([^\]]+)\]")
_TAGS_PREFIX = "- **Tags**: "
_DECISION_RE = re.compile(r"^(map|alias|split)\s*:\s*(.+)$", re.IGNORECASE)
# map:<a> + <b> puts every target on each paper (AND); split:<a> | <b> picks per paper (OR).
AND_SEP, OR_SEP = "+", "|"

logger = logging.getLogger("tag_review")


class ReviewError(Exception):
    pass


@dataclass
class Use:
    date: str
    field: str
    paper: str
    title: str
    tags: list[str]


@dataclass
class OfflistName:
    tag: str
    uses: list[Use] = field(default_factory=list)


def clean_cell(text: str) -> str:
    return " ".join(str(text).split())


def scan_posts(posts_dir: Path) -> list[tuple[str, Use]]:
    """(tag as written, use) for every tag of every paper in the posts."""
    out: list[tuple[str, Use]] = []
    for path in sorted(posts_dir.glob("*.md")):
        m = arxiv_daily._POST_NAME_RE.match(path.name)
        if not m:
            continue
        date, field_name = m.group(1), m.group(2)
        title, paper = "", ""
        for line in path.read_text(encoding="utf-8").splitlines():
            if h3 := _H3_RE.match(line):
                title, paper = clean_cell(html.unescape(h3.group(1))), ""
            elif a := _ARXIV_RE.match(line):
                paper = a.group(1)
            elif line.startswith(_TAGS_PREFIX):
                tags = [t.strip() for t in line[len(_TAGS_PREFIX):].split(",") if t.strip()]
                use = Use(date, field_name, paper, title, tags)
                out.extend((tag, use) for tag in tags)
    return out


def offlist_names(posts_dir: Path, listed: list[str]) -> dict[str, OfflistName]:
    """Tags in posts that are not in `listed`, keyed by tag_dedupe_key, most common spelling."""
    listed_keys = {tag_dedupe_key(t) for t in listed}
    spellings: dict[str, Counter] = {}
    names: dict[str, OfflistName] = {}
    for tag, use in scan_posts(posts_dir):
        key = tag_dedupe_key(tag)
        if key in listed_keys:
            continue
        spellings.setdefault(key, Counter())[tag] += 1
        names.setdefault(key, OfflistName(tag)).uses.append(use)
    for key, name in names.items():
        name.tag = spellings[key].most_common(1)[0][0]
    return names


def _read_tsv(path: Path) -> list[dict[str, str]]:
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines:
        return []
    header = lines[0].split("\t")
    return [dict(zip(header, line.split("\t"))) for line in lines[1:] if line.strip()]


def _write_tsv(path: Path, columns: list[str], rows: list[dict]) -> None:
    text = "\t".join(columns) + "\n"
    text += "".join("\t".join(clean_cell(row.get(c, "")) for c in columns) + "\n" for row in rows)
    path.write_text(text, encoding="utf-8")


def load_priors(todos_dir: Path) -> dict[str, str]:
    """The site owner's earlier decisions on names that are now off the list."""
    priors: dict[str, list[str]] = {}
    prune = todos_dir / PRUNE_REVIEW
    if prune.exists():
        for row in _read_tsv(prune):
            if row.get("decision") == "remove":
                note = f"2026-11-28 剪枝时从列表删除；notes：{row.get('notes', '')}"
                priors.setdefault(tag_dedupe_key(row["tag"]), []).append(note)
    merge = todos_dir / MERGE_REVIEW
    if merge.exists():
        for row in _read_tsv(merge):
            if row.get("decision", "").startswith("revert"):
                note = f"2026-11-27 合并复核：revert，不并入 {row.get('merged_into', '')}"
                priors.setdefault(tag_dedupe_key(row["old"]), []).append(note)
    return {key: "；".join(notes) for key, notes in priors.items()}


def decided_keys(tags_path: Path) -> set[str]:
    path = tags_path.with_name(DECISIONS_NAME)
    if not path.exists():
        return set()
    data = json.loads(path.read_text(encoding="utf-8"))
    return {tag_dedupe_key(name) for name in data.get("decisions", {})}


def _batch_states(todos_dir: Path) -> list[tuple[Path, dict]]:
    return [
        (p, json.loads(p.read_text(encoding="utf-8")))
        for p in sorted(todos_dir.glob("*-offlist-tag-review-[0-9][0-9].json"))
    ]


def batch_paths(todos_dir: Path, batch: int) -> tuple[Path, Path, Path]:
    found = sorted(todos_dir.glob(BATCH_GLOB.format(n=batch)))
    if not found:
        raise ReviewError(f"no batch {batch:02d} in {todos_dir}; run export first")
    if len(found) > 1:
        raise ReviewError(f"more than one batch {batch:02d}: {', '.join(p.name for p in found)}")
    state = found[0]
    stem = state.name[: -len(".json")]
    return state, state.with_name(stem + ".agent.tsv"), state.with_name(stem + ".tsv")


def _spread(n: int, k: int) -> list[int]:
    """k indexes spread evenly over range(n), first and last included."""
    if n <= k:
        return list(range(n))
    return sorted({round(i * (n - 1) / (k - 1)) for i in range(k)})


def _input_row(name: OfflistName, prior: str) -> dict:
    """The reviewer's columns, plus "papers" for the model (kept in the batch's .json)."""
    key = tag_dedupe_key(name.tag)
    ordered = sorted(name.uses, key=lambda u: (u.date, u.field, u.paper))

    def describe(u: Use) -> str:
        others = ", ".join(t for t in u.tags if tag_dedupe_key(t) != key) or "无"
        return f"{u.date} {u.field} {u.paper}: {u.title}（其他 tag：{others}）"

    picks = sorted({0, len(ordered) // 2, len(ordered) - 1})
    row = {
        "tag": name.tag,
        "uses": str(len(ordered)),
        "cs_ai": str(sum(u.field == "cs.AI" for u in ordered)),
        "cs_ar": str(sum(u.field == "cs.AR" for u in ordered)),
        "first_used": ordered[0].date,
        "last_used": ordered[-1].date,
        "prior": prior,
    }
    for i, pick in enumerate(picks[:EXAMPLES], start=1):
        row[f"example_{i}"] = describe(ordered[pick])
    row["papers"] = [describe(ordered[i]) for i in _spread(len(ordered), MODEL_PAPERS)]
    return row


def export(
    batch: int, size: int, posts_dir: Path, tags_path: Path, todos_dir: Path, date: str,
) -> tuple[Path, Path]:
    """Pick the `size` most used undecided names and write the batch and the reviewer's TSV."""
    if sorted(todos_dir.glob(BATCH_GLOB.format(n=batch))):
        raise ReviewError(f"batch {batch:02d} already exists")
    taken = decided_keys(tags_path)
    for _, state in _batch_states(todos_dir):
        if state.get("status") != "applied":
            taken |= {tag_dedupe_key(r["tag"]) for r in state["rows"]}
    names = offlist_names(posts_dir, arxiv_daily.load_tags(tags_path))
    candidates = sorted(
        (n for key, n in names.items() if key not in taken),
        key=lambda n: (-len(n.uses), n.tag.lower()),
    )[:size]
    if not candidates:
        raise ReviewError("no undecided off-list tags left")
    priors = load_priors(todos_dir)
    rows = [_input_row(n, priors.get(tag_dedupe_key(n.tag), "")) for n in candidates]
    stem = f"{date}-offlist-tag-review-{batch:02d}"
    state_path, agent_path = todos_dir / f"{stem}.json", todos_dir / f"{stem}.agent.tsv"
    state = {"batch": batch, "created": date, "status": "exported", "rows": rows}
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _write_tsv(agent_path, AGENT_COLUMNS, rows)
    return state_path, agent_path


def parse_decision(value: str, listed_index: dict[str, str]) -> str:
    """Normalize a decision: targets take the tag list's spelling, without repeats, sorted.

    So "map:B + a" and "Map: A + b" are the same decision, "map:A + B". A "\\|" copied
    from the guide's Markdown table counts as "|".
    """
    v = value.strip().replace("\\|", OR_SEP)
    if v.lower() in ("add", "drop", "keep"):
        return v.lower()
    m = _DECISION_RE.match(v)
    if not m:
        raise ValueError(f"{value!r} is not map:, alias:, split:, add, drop or keep")
    kind, rest = m.group(1).lower(), m.group(2)
    if AND_SEP in rest and OR_SEP in rest:
        raise ValueError(f"{value!r} mixes {AND_SEP} and {OR_SEP}")
    if kind == "split":
        if AND_SEP in rest:
            raise ValueError(f"{value!r}: split candidates are separated by {OR_SEP}")
        parts = rest.split(OR_SEP)
    else:
        if OR_SEP in rest:
            raise ValueError(f"{value!r}: {kind} targets are separated by {AND_SEP}; use split: to choose per paper")
        parts = rest.split(AND_SEP)
    targets: list[str] = []
    for part in parts:
        if not part.strip():
            raise ValueError(f"{value!r} has an empty target")
        target = listed_index.get(tag_dedupe_key(part))
        if target is None:
            raise ValueError(f"{part.strip()!r} is not in data/tags.json")
        if target not in targets:
            targets.append(target)
    if kind == "alias" and len(targets) > 1:
        raise ValueError(f"{value!r}: alias takes one target")
    if kind == "split" and len(targets) < 2:
        raise ValueError(f"{value!r}: split needs two or more different candidates; use map: for one")
    targets.sort(key=str.casefold)
    sep = f" {OR_SEP} " if kind == "split" else f" {AND_SEP} "
    return f"{kind}:{sep.join(targets)}"


def _tag_list(tags_path: Path) -> tuple[list[str], dict[str, str]]:
    """The tag list and its dedupe index; no listed tag may contain a decision separator."""
    tags = arxiv_daily.load_tags(tags_path)
    clash = [t for t in tags if AND_SEP in t or OR_SEP in t]
    if clash:
        raise ReviewError(f"listed tags contain {AND_SEP!r} or {OR_SEP!r}, which decisions use: {clash}")
    return tags, arxiv_daily.build_tag_index(tags)


def _listed_index(tags_path: Path) -> dict[str, str]:
    return _tag_list(tags_path)[1]


def guide_rules(guide_path: Path) -> str:
    """Sections 4 and 5 of the reviewer guide: the decisions and how to judge."""
    text = guide_path.read_text(encoding="utf-8")
    m = re.search(r"^## 4\. .*?(?=^## 6\. )", text, re.MULTILINE | re.DOTALL)
    if not m:
        raise ReviewError(f"{guide_path} has no sections 4 and 5 followed by a section 6")
    return m.group(0).strip()


def _load_state(state_path: Path, expected: str) -> dict:
    state = json.loads(state_path.read_text(encoding="utf-8"))
    if state.get("status") != expected:
        raise ReviewError(f"{state_path.name} is {state.get('status')!r}, expected {expected!r}")
    return state


def _check_agent_tsv(state: dict, agent_path: Path) -> list[dict[str, str]]:
    """The reviewer's rows, after checking that only the agent columns changed."""
    rows = _read_tsv(agent_path)
    if [r.get("tag") for r in rows] != [r["tag"] for r in state["rows"]]:
        raise ReviewError(f"{agent_path.name}: rows were added, removed or reordered")
    for got, want in zip(rows, state["rows"]):
        changed = [c for c in INPUT_COLUMNS if got.get(c, "") != clean_cell(want.get(c, ""))]
        if changed:
            raise ReviewError(f"{agent_path.name}: {want['tag']!r} has changed input columns: {', '.join(changed)}")
    return rows


def _model_messages(rows: list[dict], tags: list[str], rules: str, examples: str) -> list[dict]:
    blocks = []
    for i, row in enumerate(rows, start=1):
        lines = [
            f"[{i}] {row['tag']}",
            f"uses: {row['uses']} (cs.AI {row['cs_ai']}, cs.AR {row['cs_ar']}); "
            f"used {row['first_used']} to {row['last_used']}",
        ]
        if row.get("prior"):
            lines.append(f"site owner's earlier decision: {row['prior']}")
        papers = row.get("papers") or [row[c] for c in INPUT_COLUMNS if c.startswith("example_") and row.get(c)]
        shown = "all" if len(papers) == int(row["uses"]) else f"{len(papers)} spread over all dates"
        lines.append(f"papers using it ({shown}):")
        lines += [f"- {p}" for p in papers]
        blocks.append("\n".join(lines))
    content = f"""A daily arXiv digest gives each paper 1-3 tags so readers can skip or keep papers and browse tag pages across all dates. Tag pages only cover the tags in the tag list below. The names further down appear on papers but are not in that list. For each name, decide what happens to it on all of its papers.

Decide with the values and criteria of the reviewer guide below (sections 4 and 5, in Chinese). Another reviewer decides the same names independently with the same guide.

{rules}

The site owner's decisions on earlier tag merges ("keep": the merge stands; "revert": the two names stay apart; "retarget:X": merged into X instead):
{examples}

Tag list: {", ".join(tags)}

Names to decide:

{chr(10).join(blocks)}

Return strict JSON with exactly one object per name, "tag" copied verbatim, "decision" in one of the formats of section 4 (map:<tag>, map:<tag1> + <tag2>, alias:<tag>, split:<tag1> | <tag2> | ..., add, drop, keep) with every target in the tag list:
{{"decisions": [{{"tag": "<name>", "decision": "<decision>", "reason": "<one sentence in Chinese: why this target or why not merged; for split, where the papers fall>"}}]}}"""
    return [
        {"role": "system", "content": "You review the tags of a research paper digest. Output valid JSON only, no markdown fences."},
        {"role": "user", "content": content},
    ]


def _merge_examples(todos_dir: Path) -> str:
    path = todos_dir / MERGE_REVIEW
    if not path.exists():
        return "(none)"
    lines = [
        f"- {r['old']} (merged into {r['merged_into']}): {r['decision']}"
        for r in _read_tsv(path) if r.get("decision")
    ]
    return "\n".join(lines) or "(none)"


def _decision_validator(rows: list[dict], listed_index: dict[str, str], required: list[dict] | None = None):
    """Check an answer's shape; an invalid decision is kept with its error, to ask again.

    Every name of `required` (default: all of `rows`) must be answered; answers for the
    other names of `rows` are accepted too, since a model asked again about a few names
    may repeat its whole answer.
    """
    names = {tag_dedupe_key(r["tag"]): r["tag"] for r in rows}
    needed = [r["tag"] for r in (rows if required is None else required)]

    def check(result: object) -> dict:
        items = result.get("decisions") if isinstance(result, dict) else None
        if not isinstance(items, list):
            raise ValueError("response has no 'decisions' list")
        out: dict[str, dict] = {}
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("a decision is not an object")
            name = names.get(tag_dedupe_key(str(item.get("tag", ""))))
            if name is None:
                raise ValueError(f"unknown tag {item.get('tag')!r}")
            if name in out:
                raise ValueError(f"{name!r} decided twice")
            raw = clean_cell(item.get("decision", ""))
            entry = {"decision": raw, "reason": clean_cell(item.get("reason", ""))}
            try:
                entry["decision"] = parse_decision(raw, listed_index)
            except ValueError as e:
                entry["invalid"] = str(e)
            out[name] = entry
        missing = [n for n in needed if n not in out]
        if missing:
            raise ValueError(f"no decision for {missing}")
        return out

    return check


def _repair_messages(messages: list[dict], invalid: dict[str, dict]) -> list[dict]:
    """The same request again, for the names whose decision was invalid, with the errors."""
    lines = [
        f"- {name}: you answered {entry['decision']!r}, which is invalid: {entry['invalid']}"
        for name, entry in invalid.items()
    ]
    note = (
        "Your previous answer had invalid decisions:\n" + "\n".join(lines) + "\n"
        "Every target must be in the tag list above; a name of this batch that is not listed yet "
        "cannot be a target, even if it should be added. Decide these names again, in the same JSON format."
    )
    return [*messages, {"role": "user", "content": note}]


def propose(
    batch: int, tags_path: Path, todos_dir: Path, cache_dir: Path, guide_path: Path = DEFAULT_GUIDE,
) -> Path:
    """Ask the pipeline's model for its own decisions, once the reviewer agent is done.

    Decisions are saved after every call, so a rerun asks only for the names still missing.
    Names with an invalid decision are asked again up to REPAIR_ROUNDS times; one still
    invalid then is kept as it is, marked invalid, for the review table.
    """
    state_path, agent_path, _ = batch_paths(todos_dir, batch)
    state = _load_state(state_path, "exported")
    if not agent_path.exists():
        raise ReviewError(f"{agent_path.name} is missing")
    rows = _check_agent_tsv(state, agent_path)
    blank = [r["tag"] for r in rows if not r.get("agent_decision", "").strip()]
    if blank:
        raise ReviewError(
            f"the reviewer agent has not decided {len(blank)} name(s) yet (e.g. {blank[0]!r}); "
            "the model runs only after it is done"
        )
    env = {k: os.environ.get(k) for k in ("ARXIV_UPDATE_KEY", "ARXIV_UPDATE_API", "ARXIV_UPDATE_MODEL")}
    missing = [k for k, v in env.items() if not v]
    if missing:
        raise ReviewError(f"set {', '.join(missing)} first")
    tags, listed_index = _tag_list(tags_path)
    rules = guide_rules(guide_path)
    examples = _merge_examples(todos_dir)
    debug_dir = cache_dir / "debug" / "tag-review" / f"{batch:02d}"
    model = state.setdefault("model", {"name": env["ARXIV_UPDATE_MODEL"], "decisions": {}})
    decisions: dict[str, dict] = model["decisions"]
    # A rerun asks again for names without a decision and for those still invalid.
    todo = [r for r in state["rows"] if "invalid" in decisions.get(r["tag"], {"invalid": ""})]
    chunks = [todo[i : i + PROPOSE_CHUNK] for i in range(0, len(todo), PROPOSE_CHUNK)]

    def save() -> None:
        model["at"] = datetime.now(OUTPUT_TZ).isoformat(timespec="seconds")
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def ask(messages: list[dict], chunk: list[dict], label: str, required: list[dict] | None = None) -> dict:
        try:
            result, _ = arxiv_daily.call_llm(
                messages, env["ARXIV_UPDATE_API"], env["ARXIV_UPDATE_KEY"], env["ARXIV_UPDATE_MODEL"],
                logger, debug_dir=debug_dir, batch_label=label,
                validate=_decision_validator(chunk, listed_index, required),
            )
        except Exception as e:
            raise ReviewError(
                f"the model failed on {label} ({e}); {len(decisions)} decisions are saved, run propose again"
            ) from e
        return result

    for n, chunk in enumerate(chunks, start=1):
        print(f"[{n}/{len(chunks)}] {len(chunk)} names", file=sys.stderr, flush=True)
        # Named after the batch row of the chunk's first name, so a rerun does not reuse names.
        label = f"tag_review_{batch:02d}_row{state['rows'].index(chunk[0]) + 1:03d}"
        messages = _model_messages(chunk, tags, rules, examples)
        decisions.update(ask(messages, chunk, label))
        save()
        for round_ in range(1, REPAIR_ROUNDS + 1):
            invalid = {r["tag"]: decisions[r["tag"]] for r in chunk if "invalid" in decisions[r["tag"]]}
            if not invalid:
                break
            print(f"  asking again for {len(invalid)} invalid decision(s)", file=sys.stderr, flush=True)
            again = [r for r in chunk if r["tag"] in invalid]
            answer = ask(_repair_messages(messages, invalid), chunk, f"{label}_repair{round_}", required=again)
            decisions.update({name: answer[name] for name in invalid})
            save()
    state["status"] = "proposed"
    save()
    return state_path


def merge(batch: int, tags_path: Path, todos_dir: Path) -> tuple[Path, Counter]:
    """Compare the two rounds and write the review table, conflicts first."""
    state_path, agent_path, review_path = batch_paths(todos_dir, batch)
    state = _load_state(state_path, "proposed")
    rows = _check_agent_tsv(state, agent_path)
    listed_index = _listed_index(tags_path)
    errors, merged = [], []
    for row, inputs in zip(rows, state["rows"]):
        try:
            agent = parse_decision(row.get("agent_decision", ""), listed_index)
        except ValueError as e:
            errors.append(f"{inputs['tag']}: {e}")
            continue
        model = state["model"]["decisions"][inputs["tag"]]
        agree = "invalid" not in model and agent == model["decision"]
        model_decision, model_reason = model["decision"], model["reason"]
        if "invalid" in model:
            model_decision = f"(invalid) {model_decision}"
            model_reason = f"{model_reason}（无效：{model['invalid']}）"
        merged.append({
            **inputs,
            "status": "agree" if agree else "conflict",
            "model_decision": model_decision, "model_reason": model_reason,
            "agent_decision": agent, "agent_reason": row.get("agent_reason", ""),
            "suggestion": agent if agree else "",
        })
    if errors:
        raise ReviewError(
            f"{agent_path.name} has {len(errors)} invalid decision(s); send them back to the reviewer agent:\n"
            + "\n".join(f"  {e}" for e in errors)
        )
    merged.sort(key=lambda r: r["status"] != "conflict")
    _write_tsv(review_path, REVIEW_COLUMNS, merged)
    state["status"] = "merged"
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return review_path, Counter(r["status"] for r in merged)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Review the off-list tags in posts, batch by batch")
    parser.add_argument("--posts", default=str(DEFAULT_POSTS_DIR), help="Posts directory (default: %(default)s)")
    parser.add_argument("--tags", default=str(DEFAULT_TAGS_PATH), help="Path to tags.json (default: %(default)s)")
    parser.add_argument("--todos", default=str(DEFAULT_TODOS_DIR), help="Batch directory (default: %(default)s)")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("export", help="Pick names and write the reviewer agent's TSV")
    p.add_argument("batch", type=int)
    p.add_argument("--size", type=int, default=200, help="Names in the batch (default: %(default)s)")
    p.add_argument("--date", help="Date in the file names (default: today)")
    p = sub.add_parser("propose", help="Ask the pipeline's model, after the reviewer agent is done")
    p.add_argument("batch", type=int)
    p.add_argument("--cache-dir", help="Cache directory for debug output (default: ~/.cache/arxiv-update)")
    p.add_argument("--guide", default=str(DEFAULT_GUIDE), help="Reviewer guide (default: %(default)s)")
    p = sub.add_parser("merge", help="Compare both rounds and write the review table")
    p.add_argument("batch", type=int)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s", stream=sys.stderr)
    tags_path, todos_dir = Path(args.tags), Path(args.todos)
    try:
        if args.command == "export":
            date = args.date or datetime.now(OUTPUT_TZ).date().isoformat()
            state_path, agent_path = export(args.batch, args.size, Path(args.posts), tags_path, todos_dir, date)
            rows = json.loads(state_path.read_text(encoding="utf-8"))["rows"]
            print(f"{len(rows)} names ({rows[0]['uses']} to {rows[-1]['uses']} uses)")
            print(f"For the reviewer agent: {agent_path}")
        elif args.command == "propose":
            cache_dir = Path(args.cache_dir) if args.cache_dir else Path.home() / ".cache" / "arxiv-update"
            state_path = propose(args.batch, tags_path, todos_dir, cache_dir, Path(args.guide))
            print(f"Model decisions saved in {state_path}")
        else:
            review_path, counts = merge(args.batch, tags_path, todos_dir)
            print(f"{counts['conflict']} conflict(s), {counts['agree']} agreed: {review_path}")
    except ReviewError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

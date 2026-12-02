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
import shutil
import subprocess
import sys
import tempfile
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable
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
    "tag", "uses", "paper_count", "cs_ai", "cs_ar", "first_used", "last_used", "prior",
    *[f"example_{i}" for i in range(1, EXAMPLES + 1)],
]
AGENT_COLUMNS = [*INPUT_COLUMNS, "agent_decision", "agent_reason"]
# Decision columns first: the example columns are long.
REVIEW_COLUMNS = [
    "tag", "uses", "paper_count", "cs_ai", "cs_ar", "status", "model_decision", "agent_decision", "suggestion",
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
        # A paper can be in several posts, so it may have fewer papers than uses.
        "paper_count": str(len({u.paper for u in ordered})),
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


def check_split_papers(decision: str, row: dict) -> str:
    """A name on a single paper cannot split: its one paper's choice is the name's decision.

    Counted in papers, not uses: one paper in two posts is still one paper.
    """
    if decision.startswith("split:") and int(row["paper_count"]) < 2:
        raise ValueError("split needs two or more papers, and this name has one; decide it directly")
    return decision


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


def _check_agent_tsv(
    state: dict, agent_path: Path, columns: list[str] = INPUT_COLUMNS, key=lambda r: r.get("tag"),
) -> list[dict[str, str]]:
    """The reviewer's rows, after checking that only the agent columns changed."""
    rows = _read_tsv(agent_path)
    if [key(r) for r in rows] != [key(r) for r in state["rows"]]:
        raise ReviewError(f"{agent_path.name}: rows were added, removed or reordered")
    for got, want in zip(rows, state["rows"]):
        changed = [c for c in columns if got.get(c, "") != clean_cell(want.get(c, ""))]
        if changed:
            raise ReviewError(f"{agent_path.name}: {key(want)!r} has changed input columns: {', '.join(changed)}")
    return rows


def _model_messages(rows: list[dict], tags: list[str], rules: str, examples: str) -> list[dict]:
    blocks = []
    for i, row in enumerate(rows, start=1):
        lines = [
            f"[{i}] {row['tag']}",
            f"uses: {row['uses']} (cs.AI {row['cs_ai']}, cs.AR {row['cs_ar']}) on {row['paper_count']} paper(s); "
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
    rows_by_name = {r["tag"]: r for r in rows}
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
                entry["decision"] = check_split_papers(parse_decision(raw, listed_index), rows_by_name[name])
            except ValueError as e:
                entry["invalid"] = str(e)
            out[name] = entry
        missing = [n for n in needed if n not in out]
        if missing:
            raise ValueError(f"no decision for {missing}")
        return out

    return check


def _repair_messages(messages: list[dict], invalid: dict[str, dict], describe, hint: str) -> list[dict]:
    """The same request again, for the items whose answer was invalid, with the errors."""
    lines = [
        f"- {describe(key)}: you answered {entry['decision']!r}, which is invalid: {entry['invalid']}"
        for key, entry in invalid.items()
    ]
    note = (
        "Your previous answer had invalid decisions:\n" + "\n".join(lines) + "\n"
        + hint + " Decide these again, in the same JSON format."
    )
    return [*messages, {"role": "user", "content": note}]


def _model_env() -> dict[str, str]:
    env = {k: os.environ.get(k) for k in ("ARXIV_UPDATE_KEY", "ARXIV_UPDATE_API", "ARXIV_UPDATE_MODEL")}
    missing = [k for k, v in env.items() if not v]
    if missing:
        raise ReviewError(f"set {', '.join(missing)} first")
    return env  # type: ignore[return-value]


@dataclass
class Engine:
    """Who answers in the model round: call(messages, label, validate) -> validated answer."""
    name: str
    call: Callable[[list[dict], str, Callable], dict]
    workers: int = 1
    close: Callable[[], None] = lambda: None


def pipeline_engine(debug_dir: Path) -> Engine:
    """The pipeline's own model, through its API (ARXIV_UPDATE_*)."""
    env = _model_env()

    def call(messages: list[dict], label: str, validate) -> dict:
        result, _ = arxiv_daily.call_llm(
            messages, env["ARXIV_UPDATE_API"], env["ARXIV_UPDATE_KEY"], env["ARXIV_UPDATE_MODEL"],
            logger, debug_dir=debug_dir, batch_label=label, validate=validate,
        )
        return result

    return Engine(env["ARXIV_UPDATE_MODEL"], call)


# The Codex round reads the posts itself (more papers, summaries) in a read-only sandbox,
# in a temporary copy of _posts/ and data/tags.json, so the review's files, with the
# other round's answers, are not where it works; several chunks run at once.
CODEX_WORKERS = 4
CODEX_ATTEMPTS = 2
CODEX_TIMEOUT = 3600
CODEX_CHUNK = {"names": 20, "split": 20, "mapping": 30, "fallback": 10}
CODEX_SCHEMAS = {
    "names": ("decisions", {"tag": {"type": "string"}, "decision": {"type": "string"}, "reason": {"type": "string"}}),
    "split": ("choices", {"row": {"type": "integer"}, "choice": {"type": "string"}, "reason": {"type": "string"}}),
    "mapping": ("decisions", {"row": {"type": "integer"}, "decision": {"type": "string"}, "reason": {"type": "string"}}),
}


def _codex_schema(kind: str) -> dict:
    key, props = CODEX_SCHEMAS[kind]
    item = {"type": "object", "additionalProperties": False, "required": list(props), "properties": props}
    return {"type": "object", "additionalProperties": False, "required": [key],
            "properties": {key: {"type": "array", "items": item}}}


class NotBlind(ReviewError):
    """The model round saw the files of the review it answers."""


def codex_prompt(messages: list[dict]) -> str:
    """The chat messages as one Codex prompt, with what it may read."""
    note = (
        "You work in a copy of this site's posts and tag list (the current directory): _posts/ holds the "
        "daily posts, data/tags.json the tag list. To judge, you may grep _posts/ for more papers that use "
        "a name and read a paper's '- **Summary**:' line. Use only the files in the current directory, do "
        "not read anything outside it, do not look for other reviewers' conclusions, and do not modify any "
        "file. Your final answer is the JSON only."
    )
    system = [m["content"] for m in messages if m["role"] == "system"]
    turns = [m["content"] for m in messages if m["role"] != "system"]
    return "\n\n".join([*system, note, "\n\n---\n\n".join(turns)])


def codex_workspace(posts_dir: Path, tags_path: Path) -> Path:
    """A temporary directory holding only what the model round may read."""
    root = Path(tempfile.mkdtemp(prefix="tag-review-codex-"))
    shutil.copytree(posts_dir, root / "_posts")
    (root / "data").mkdir()
    shutil.copy2(tags_path, root / "data" / "tags.json")
    return root


def codex_engine(debug_dir: Path, kind: str, forbid: str, posts_dir: Path, tags_path: Path) -> Engine:
    """Codex in a read-only sandbox in a copy of the posts and tag list.

    A call whose log mentions `forbid` (the review's file names) fails with NotBlind.
    """
    try:
        version = subprocess.run(["codex", "--version"], capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError) as e:
        raise ReviewError(f"codex is not available ({e})") from e
    workspace = codex_workspace(posts_dir, tags_path)

    def call(messages: list[dict], label: str, validate) -> dict:
        debug_dir.mkdir(parents=True, exist_ok=True)
        prompt = codex_prompt(messages)
        (debug_dir / f"{label}.prompt.txt").write_text(prompt, encoding="utf-8")
        schema = debug_dir / f"{label}.schema.json"
        schema.write_text(json.dumps(_codex_schema(kind)), encoding="utf-8")
        out = debug_dir / f"{label}.out.json"
        error: Exception | None = None
        for attempt in range(1, CODEX_ATTEMPTS + 1):
            out.unlink(missing_ok=True)
            proc = subprocess.run(
                ["codex", "exec", "-s", "read-only", "--ephemeral", "--skip-git-repo-check", "-C", str(workspace),
                 "--output-schema", str(schema), "-o", str(out), "-"],
                input=prompt, capture_output=True, text=True, timeout=CODEX_TIMEOUT,
            )
            log = debug_dir / f"{label}.attempt{attempt}.log"
            log.write_text(proc.stderr, encoding="utf-8")
            if forbid in proc.stderr or forbid in proc.stdout:
                raise NotBlind(f"its log {log} mentions {forbid!r}: it may have read the other round's answers")
            try:
                if proc.returncode != 0:
                    raise RuntimeError(f"codex exited with {proc.returncode}")
                return validate(json.loads(out.read_text(encoding="utf-8")))
            except (OSError, RuntimeError, ValueError) as e:
                error = e
                logger.error(f"[TagReview] {label} attempt {attempt} failed: {e}")
        raise error  # type: ignore[misc]

    return Engine(f"codex ({version})", call, CODEX_WORKERS, lambda: shutil.rmtree(workspace, ignore_errors=True))


def _model_round(
    state_path: Path, state: dict, key, chunk_size: int, label: str, build_messages, make_validator,
    describe, hint: str, engine: Engine,
) -> None:
    """Run _ask_in_chunks, then let the engine clean up (Codex's temporary copy)."""
    try:
        _ask_in_chunks(state_path, state, key, chunk_size, label, build_messages, make_validator, describe, hint, engine)
    finally:
        engine.close()


def _ask_in_chunks(
    state_path: Path, state: dict, key, chunk_size: int, label: str, build_messages, make_validator,
    describe, hint: str, engine: Engine,
) -> None:
    """Ask the engine about the state's rows in chunks; its answers go to state["model"].

    Answers are saved after every call, so a rerun asks only for rows without a valid
    answer. Rows with an invalid answer are asked again up to REPAIR_ROUNDS times; one
    still invalid then is kept as it is, marked invalid, for the review table. Chunks
    run engine.workers at a time.
    """
    rows = state["rows"]
    model = state.setdefault("model", {"name": engine.name, "decisions": {}})
    decisions: dict[str, dict] = model["decisions"]
    if decisions and model.get("name") != engine.name:
        raise ReviewError(
            f"the saved answers come from {model.get('name')!r}; resume with that engine, or start over with --again"
        )
    todo = [r for r in rows if "invalid" in decisions.get(key(r), {"invalid": ""})]
    chunks = [todo[i : i + chunk_size] for i in range(0, len(todo), chunk_size)]
    lock = threading.Lock()

    def save() -> None:
        model["at"] = datetime.now(OUTPUT_TZ).isoformat(timespec="seconds")
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def ask(messages: list[dict], chunk: list[dict], call: str, required: list[dict] | None = None) -> dict:
        try:
            return engine.call(messages, call, make_validator(chunk, required))
        except NotBlind as e:
            raise ReviewError(f"{call} is not blind: {e}; its answers are not used") from e
        except Exception as e:
            raise ReviewError(f"the model failed on {call} ({e})") from e

    def run(n: int, chunk: list[dict]) -> None:
        # Named after the row of the chunk's first item, so a rerun does not reuse names.
        call = f"{label}_row{rows.index(chunk[0]) + 1:03d}"
        print(f"[{n}/{len(chunks)}] {len(chunk)} rows ({call})", file=sys.stderr, flush=True)
        messages = build_messages(chunk)
        answer = ask(messages, chunk, call)
        with lock:
            decisions.update(answer)
            save()
        for round_ in range(1, REPAIR_ROUNDS + 1):
            with lock:
                invalid = {key(r): decisions[key(r)] for r in chunk if "invalid" in decisions[key(r)]}
            if not invalid:
                break
            print(f"  {call}: asking again for {len(invalid)} invalid answer(s)", file=sys.stderr, flush=True)
            again = [r for r in chunk if key(r) in invalid]
            answer = ask(_repair_messages(messages, invalid, describe, hint), chunk, f"{call}_repair{round_}", again)
            with lock:
                decisions.update({k: answer[k] for k in invalid})
                save()

    errors: list[str] = []
    with ThreadPoolExecutor(max_workers=max(1, engine.workers)) as pool:
        futures = [pool.submit(run, n, chunk) for n, chunk in enumerate(chunks, start=1)]
        for future in futures:
            try:
                future.result()
            except ReviewError as e:
                errors.append(str(e))
    if errors:
        raise ReviewError(
            f"{len(errors)} call(s) failed, e.g. {errors[0]}; {len(decisions)} answers are saved, run it again"
        )
    state["status"] = "proposed"
    save()


def _restart_model_round(state_path: Path, state: dict, review_path: Path) -> None:
    """For --again: keep the earlier model round in model_runs and ask anew.

    Only while the review table has no final decision yet.
    """
    if state.get("status") not in ("proposed", "merged"):
        raise ReviewError(f"{state_path.name} is {state.get('status')!r}; --again needs a finished model round")
    if review_path.exists() and any(r.get("decision", "").strip() for r in _read_tsv(review_path)):
        raise ReviewError(f"{review_path.name} already has final decisions; --again would lose their basis")
    state.setdefault("model_runs", []).append(state.pop("model"))
    state["status"] = "exported"
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def make_engine(
    name: str, cache_dir: Path, debug_name: str, kind: str, forbid: str,
    posts_dir: Path = DEFAULT_POSTS_DIR, tags_path: Path = DEFAULT_TAGS_PATH,
) -> Engine:
    debug_dir = cache_dir / "debug" / "tag-review" / debug_name
    if name == "pipeline":
        return pipeline_engine(debug_dir)
    if name == "codex":
        return codex_engine(debug_dir.with_name(debug_name + "-codex"), kind, forbid, posts_dir, tags_path)
    raise ReviewError(f"unknown engine {name!r}")


def _reviewer_done(rows: list[dict], column: str, key) -> None:
    blank = [key(r) for r in rows if not r.get(column, "").strip()]
    if blank:
        raise ReviewError(
            f"the reviewer agent has not filled {len(blank)} row(s) yet (e.g. {blank[0]!r}); "
            "the model runs only after it is done"
        )


def propose(
    batch: int, tags_path: Path, todos_dir: Path, cache_dir: Path, guide_path: Path = DEFAULT_GUIDE,
    engine: str = "codex", again: bool = False, posts_dir: Path = DEFAULT_POSTS_DIR,
) -> Path:
    """The model round's own decisions, once the reviewer agent is done."""
    state_path, agent_path, review_path = batch_paths(todos_dir, batch)
    state = json.loads(state_path.read_text(encoding="utf-8"))
    if again:
        _restart_model_round(state_path, state, review_path)
    state = _load_state(state_path, "exported")
    if not agent_path.exists():
        raise ReviewError(f"{agent_path.name} is missing")
    _reviewer_done(_check_agent_tsv(state, agent_path), "agent_decision", lambda r: r["tag"])
    tags, listed_index = _tag_list(tags_path)
    rules, examples = guide_rules(guide_path), _merge_examples(todos_dir)
    eng = make_engine(engine, cache_dir, f"{batch:02d}", "names", f"offlist-tag-review-{batch:02d}", posts_dir, tags_path)
    _model_round(
        state_path, state, key=lambda r: r["tag"], label=f"tag_review_{batch:02d}",
        chunk_size=CODEX_CHUNK["names"] if engine == "codex" else PROPOSE_CHUNK,
        build_messages=lambda chunk: _model_messages(chunk, tags, rules, examples),
        make_validator=lambda chunk, required: _decision_validator(chunk, listed_index, required),
        describe=lambda name: name,
        hint="Every target must be in the tag list above; a name of this batch that is not listed yet "
             "cannot be a target, even if it should be added.",
        engine=eng,
    )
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
            agent = check_split_papers(parse_decision(row.get("agent_decision", ""), listed_index), inputs)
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


_OVERVIEW_LINE_RE = re.compile(r"^(- \*\*\d+ 篇[^*\n]+\*\*：|\*\*整体趋势\*\*：)")


@dataclass
class Applied:
    """What apply did, or would do with dry_run."""
    added: list[str]
    aliases: dict[str, str]
    events: list[dict]
    posts: dict[str, str]
    fallback: list[dict]
    split: list[str]
    pending: list[str]
    counts: Counter


def final_decisions(rows: list[dict], tags: list[str]) -> tuple[dict[str, str], list[str]]:
    """The final decision per name (an "ok" takes the suggestion); blank ones are left out.

    A target may be a name that the same batch adds. Returns (decisions, pending names).
    """
    def chosen(row: dict) -> str:
        d = row.get("decision", "").strip()
        if d.lower() == "ok":
            if not row.get("suggestion"):
                raise ValueError("ok, but the two rounds disagree, so there is no suggestion to take")
            return row["suggestion"]
        return d

    errors, decided, pending = [], {}, []
    for row in rows:
        try:
            value = chosen(row)
        except ValueError as e:
            errors.append(f"{row['tag']}: {e}")
            continue
        if not value:
            pending.append(row["tag"])
        else:
            decided[row["tag"]] = value
    adds = [name for name, value in decided.items() if value.lower() == "add"]
    index = arxiv_daily.build_tag_index([*tags, *adds])
    batch_keys = {tag_dedupe_key(r["tag"]) for r in rows}
    decisions = {}
    by_name = {r["tag"]: r for r in rows}
    for name, value in decided.items():
        try:
            decisions[name] = check_split_papers(parse_decision(value, index), by_name[name])
        except ValueError as e:
            hint = ""
            m = _DECISION_RE.match(value.strip())
            if m and any(tag_dedupe_key(t) in batch_keys for t in re.split(r"[+|]", m.group(2))):
                hint = " (a name of this batch can be a target only if the batch adds it)"
            errors.append(f"{name}: {e}{hint}")
    if errors:
        raise ReviewError(f"{len(errors)} invalid decision(s):\n" + "\n".join(f"  {e}" for e in errors))
    return decisions, pending


def _rewrite_tags(tags: list[str], plan: dict[str, tuple[str, list[str]]], listed: set[str]):
    """Apply map/alias/drop decisions to one paper's tags: (tags after, events, dropped-blocked).

    Renames come first, so a drop sees the tags they bring; a drop that would leave the
    paper without a listed tag is not done and reported instead.
    """
    current, steps, blocked = list(tags), [], []
    for phase in ("rename", "drop"):
        for tag in list(current):
            kind, targets = plan.get(tag_dedupe_key(tag), (None, []))
            if kind is None or (kind == "drop") != (phase == "drop"):
                continue
            i = current.index(tag)
            rest = current[:i] + current[i + 1:]
            if kind == "drop":
                if not any(tag_dedupe_key(t) in listed for t in rest):
                    blocked.append(tag)
                    continue
                after = rest
            else:
                present = {tag_dedupe_key(t) for t in rest}
                after = current[:i] + [t for t in targets if tag_dedupe_key(t) not in present] + current[i + 1:]
            steps.append((tag, kind, [] if kind == "drop" else targets, list(current), after))
            current = after
    return current, steps, blocked


def _check_changed_lines(name: str, old: str, new: str) -> None:
    """Only Tags lines and the header's tag overview may change."""
    a, b = old.split("\n"), new.split("\n")
    if len(a) != len(b):
        raise ReviewError(f"{name}: the rewrite changed the number of lines")
    for x, y in zip(a, b):
        if x != y and not (x.startswith(_TAGS_PREFIX) or (_OVERVIEW_LINE_RE.match(x) and _OVERVIEW_LINE_RE.match(y))):
            raise ReviewError(f"{name}: the rewrite changed a line it must not touch: {x[:80]!r}")


def plan_apply(batch: int, posts_dir: Path, tags_path: Path, todos_dir: Path, date: str) -> Applied:
    """Work out a batch's adds and post rewrites (step 6) without writing anything."""
    state_path, _, review_path = batch_paths(todos_dir, batch)
    state = _load_state(state_path, "merged")
    rows = _read_tsv(review_path)
    if sorted(r["tag"] for r in rows) != sorted(r["tag"] for r in state["rows"]):
        raise ReviewError(f"{review_path.name} does not have the batch's names")
    tags, _ = _tag_list(tags_path)
    decisions, pending = final_decisions(rows, tags)
    listed_keys = {tag_dedupe_key(t) for t in tags}
    added = [n for n, d in decisions.items() if d == "add" and tag_dedupe_key(n) not in listed_keys]
    listed = listed_keys | {tag_dedupe_key(n) for n in added}
    plan: dict[str, tuple[str, list[str]]] = {}
    aliases: dict[str, str] = {}
    for name, d in decisions.items():
        kind = d.split(":", 1)[0]
        if kind in ("map", "alias"):
            plan[tag_dedupe_key(name)] = (kind, [t.strip() for t in d.split(":", 1)[1].split(AND_SEP)])
            if kind == "alias":
                aliases[name] = plan[tag_dedupe_key(name)][1][0]
        elif kind == "drop":
            plan[tag_dedupe_key(name)] = ("drop", [])
    events, posts, fallback = [], {}, []
    for path in sorted(posts_dir.glob("*.md")):
        if not arxiv_daily._POST_NAME_RE.match(path.name):
            continue
        old = path.read_text(encoding="utf-8")
        lines, paper, changed = old.split("\n"), "", False
        for i, line in enumerate(lines):
            if a := _ARXIV_RE.match(line):
                paper = a.group(1)
            elif line.startswith(_TAGS_PREFIX):
                tags_before = [t.strip() for t in line[len(_TAGS_PREFIX):].split(",") if t.strip()]
                after, steps, blocked = _rewrite_tags(tags_before, plan, listed)
                fallback += [{"post": path.name, "paper": paper, "tag": t} for t in blocked]
                for tag, kind, targets, before, after_step in steps:
                    events.append({
                        "event": "rewrite", "date": date, "batch": batch, "post": path.name, "paper": paper,
                        "from": tag, "decision": kind, "to": targets, "before": before, "after": after_step,
                    })
                if after != tags_before:
                    lines[i], changed = _TAGS_PREFIX + ", ".join(after), True
        if changed:
            new = arxiv_daily.rebuild_tag_overview("\n".join(lines))
            _check_changed_lines(path.name, old, new)
            posts[path.name] = new
    counts = Counter(d.split(":", 1)[0] + (" AND" if f" {AND_SEP} " in d else "") for d in decisions.values())
    split = [n for n, d in decisions.items() if d.startswith("split:")]
    return Applied(added, aliases, events, posts, fallback, split, pending, counts)


def _site_path(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(SITE_ROOT))
    except ValueError:
        return path.name


def apply(batch: int, posts_dir: Path, tags_path: Path, todos_dir: Path, date: str, dry_run: bool = False) -> Applied:
    """Step 6 of a reviewed batch: add the tags, then rewrite the posts and record it all.

    Added tags join the list without probation. split names keep their posts for the
    per-paper step and are recorded as pending; blank decisions are left for a later batch.
    tag_mapping.json is generated again from all alias decisions.
    """
    result = plan_apply(batch, posts_dir, tags_path, todos_dir, date)
    if result.aliases and not mapping_is_tidy(tags_path):
        raise ReviewError("tag_mapping.json is not tidied up yet; run mapping-apply before applying aliases")
    if dry_run:
        return result
    state_path, _, review_path = batch_paths(todos_dir, batch)
    state = _load_state(state_path, "merged")
    rows = {r["tag"]: r for r in _read_tsv(review_path)}
    decisions, _ = final_decisions(list(rows.values()), arxiv_daily.load_tags(tags_path))
    now = datetime.now(OUTPUT_TZ).isoformat(timespec="seconds")
    source = _site_path(review_path)

    for name, text in result.posts.items():
        (posts_dir / name).write_text(text, encoding="utf-8")

    with open(tags_path, encoding="utf-8") as f:
        payload = json.load(f)
    payload["tags"] = [*payload.get("tags", []), *result.added]
    payload["updated_at"] = now
    arxiv_daily._atomic_write_json(tags_path, payload)

    decisions_path = tags_path.with_name(DECISIONS_NAME)
    record = json.loads(decisions_path.read_text(encoding="utf-8")) if decisions_path.exists() else {}
    record.setdefault("decisions", {})
    for name, d in decisions.items():
        entry = {"decision": d, "batch": batch, "date": date, "source": source}
        if rows[name].get("notes"):
            entry["notes"] = rows[name]["notes"]
        if d.startswith("split:"):
            entry["status"] = "split pending"
        record["decisions"][name] = entry
    record.setdefault("reviews", []).append({
        "batch": batch, "applied_at": now, "source": source, "counts": dict(result.counts),
        "added": result.added, "rewrites": len(result.events), "posts": len(result.posts),
        "drop_blocked": result.fallback, "pending": result.pending,
    })
    decisions_path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if result.aliases:
        write_mapping(tags_path, record)

    arxiv_daily.append_tag_log(tags_path, result.events)

    state["status"] = "applied"
    state["applied"] = {"at": now, "rewrites": len(result.events), "posts": len(result.posts)}
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


# ---------------------------------------------------------------------------
# Step 7: split names, decided paper by paper
# ---------------------------------------------------------------------------

SPLIT_GLOB = "*-offlist-tag-review-{n:02d}-split.json"
# Papers per model call; each comes with its summary.
SPLIT_CHUNK = 20
SPLIT_INPUT_COLUMNS = ["tag", "candidates", "paper", "posts", "title", "other_tags", "summary"]
SPLIT_AGENT_COLUMNS = [*SPLIT_INPUT_COLUMNS, "agent_choice", "agent_reason"]
SPLIT_REVIEW_COLUMNS = [
    "tag", "paper", "status", "model_choice", "agent_choice", "suggestion", "decision", "notes",
    "model_reason", "agent_reason", "candidates", "title", "other_tags", "posts", "summary",
]
_SUMMARY_PREFIX = "- **Summary**: "


def split_key(row: dict) -> str:
    return f"{row['paper']}|{row['tag']}"


def guide_split_rules(guide_path: Path) -> str:
    """Section 8 of the reviewer guide: the per-paper choices and how to judge."""
    text = guide_path.read_text(encoding="utf-8")
    m = re.search(r"^## 8\. .*?(?=^## 9\. )", text, re.MULTILINE | re.DOTALL)
    if not m:
        raise ReviewError(f"{guide_path} has no section 8 followed by a section 9")
    return m.group(0).strip()


def parse_choice(value: str, candidates: list[str]) -> str:
    """Normalize a per-paper choice: "drop", or candidates joined by " + ", sorted."""
    v = value.strip()
    if v.lower() == "drop":
        return "drop"
    if OR_SEP in v:
        raise ValueError(f"{value!r}: choose one or more candidates joined by {AND_SEP}, or drop")
    index = {tag_dedupe_key(c): c for c in candidates}
    chosen: list[str] = []
    for part in v.split(AND_SEP):
        if not part.strip():
            raise ValueError(f"{value!r} has an empty choice")
        tag = index.get(tag_dedupe_key(part))
        if tag is None:
            raise ValueError(f"{part.strip()!r} is not a candidate ({f' {OR_SEP} '.join(candidates)})")
        if tag not in chosen:
            chosen.append(tag)
    return f" {AND_SEP} ".join(sorted(chosen, key=str.casefold))


def split_paths(todos_dir: Path, batch: int) -> tuple[Path, Path, Path]:
    found = sorted(todos_dir.glob(SPLIT_GLOB.format(n=batch)))
    if not found:
        raise ReviewError(f"no per-paper table for batch {batch:02d} in {todos_dir}; run split-export first")
    state = found[0]
    stem = state.name[: -len(".json")]
    return state, state.with_name(stem + ".agent.tsv"), state.with_name(stem + ".tsv")


def _scan_papers(posts_dir: Path):
    """(post, arXiv id, title, tags, summary) for every paper in the posts."""
    for path in sorted(posts_dir.glob("*.md")):
        if not arxiv_daily._POST_NAME_RE.match(path.name):
            continue
        title = paper = summary = ""
        tags: list[str] | None = None
        for line in path.read_text(encoding="utf-8").splitlines() + [""]:
            if (h3 := _H3_RE.match(line)) or not line:
                if tags is not None:
                    yield path.name, paper, title, tags, summary
                tags, summary = None, ""
                if h3:
                    title, paper = clean_cell(html.unescape(h3.group(1))), ""
            elif a := _ARXIV_RE.match(line):
                paper = a.group(1)
            elif line.startswith(_TAGS_PREFIX):
                tags = [t.strip() for t in line[len(_TAGS_PREFIX):].split(",") if t.strip()]
            elif line.startswith(_SUMMARY_PREFIX):
                summary = clean_cell(arxiv_daily._unescape_md_inline(line[len(_SUMMARY_PREFIX):]))


def split_export(batch: int, posts_dir: Path, tags_path: Path, todos_dir: Path, date: str) -> tuple[Path, Path]:
    """One row per paper carrying a split name of an applied batch, for the per-paper choice."""
    if sorted(todos_dir.glob(SPLIT_GLOB.format(n=batch))):
        raise ReviewError(f"the per-paper table of batch {batch:02d} already exists")
    _load_state(batch_paths(todos_dir, batch)[0], "applied")
    decisions_path = tags_path.with_name(DECISIONS_NAME)
    decided = json.loads(decisions_path.read_text(encoding="utf-8")).get("decisions", {}) if decisions_path.exists() else {}
    names = {
        tag_dedupe_key(name): (name, [t.strip() for t in d["decision"].split(":", 1)[1].split(OR_SEP)])
        for name, d in decided.items()
        if d.get("batch") == batch and d.get("status") == "split pending"
    }
    if not names:
        raise ReviewError(f"batch {batch:02d} has no split names waiting for the per-paper step")
    found: dict[tuple[str, str], dict] = {}
    for post, paper, title, tags, summary in _scan_papers(posts_dir):
        for tag in tags:
            key = tag_dedupe_key(tag)
            if key not in names:
                continue
            name, candidates = names[key]
            row = found.setdefault((paper, name), {"tag": name, "candidates": f" {OR_SEP} ".join(candidates),
                                                   "paper": paper, "posts": []})
            row["posts"].append(post)
            # The latest post's title, tags and summary.
            row.update(title=title, summary=summary,
                       other_tags=", ".join(t for t in tags if tag_dedupe_key(t) != key) or "无")
    order = list(n for n, _ in names.values())
    rows = sorted(found.values(), key=lambda r: (order.index(r["tag"]), r["posts"][0], r["paper"]))
    for row in rows:
        row["posts"] = ", ".join(row["posts"])
    stem = f"{date}-offlist-tag-review-{batch:02d}-split"
    state_path, agent_path = todos_dir / f"{stem}.json", todos_dir / f"{stem}.agent.tsv"
    state = {"batch": batch, "kind": "split", "created": date, "status": "exported", "rows": rows}
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _write_tsv(agent_path, SPLIT_AGENT_COLUMNS, rows)
    return state_path, agent_path


def _split_messages(rows: list[dict], rules: str) -> list[dict]:
    blocks = [
        f"[{i}] name: {r['tag']}\ncandidates: {r['candidates']}\npaper: {r['paper']} (posts: {r['posts']})\n"
        f"title: {r['title']}\nother tags: {r['other_tags']}\nsummary: {r['summary']}"
        for i, r in enumerate(rows, start=1)
    ]
    content = f"""A daily arXiv digest gives each paper 1-3 tags from a tag list. Each paper below carries an old tag ("name") that is not in the list and covers several distinct topics; reviewers chose the candidate tags it splits into. For each paper, choose what the name becomes on that paper.

Decide with the rules of the reviewer guide below (section 8, in Chinese). Another reviewer decides the same papers independently with the same rules.

{rules}

Papers:

{chr(10).join(blocks)}

Return strict JSON with exactly one object per paper, "row" being its number above, "choice" one of that paper's candidates, several of them joined by " + ", or "drop":
{{"choices": [{{"row": 1, "choice": "<choice>", "reason": "<one sentence in Chinese: what the paper is about and why this choice>"}}]}}"""
    return [
        {"role": "system", "content": "You review the tags of a research paper digest. Output valid JSON only, no markdown fences."},
        {"role": "user", "content": content},
    ]


def _split_parse(raw: str, row: dict) -> str:
    return parse_choice(raw, row["candidates"].split(f" {OR_SEP} "))


def _choice_validator(rows: list[dict], required: list[dict] | None = None, key=split_key, parse=_split_parse):
    """Like _decision_validator, for per-paper choices numbered by their row in the call.

    parse(raw choice, row) normalizes a choice or raises ValueError.
    """
    needed = [key(r) for r in (rows if required is None else required)]

    def check(result: object) -> dict:
        items = result.get("choices") if isinstance(result, dict) else None
        if not isinstance(items, list):
            raise ValueError("response has no 'choices' list")
        out: dict[str, dict] = {}
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("a choice is not an object")
            try:
                row = rows[int(item.get("row")) - 1]
            except (TypeError, ValueError, IndexError):
                raise ValueError(f"unknown row {item.get('row')!r}") from None
            row_key = key(row)
            if row_key in out:
                raise ValueError(f"row {item.get('row')} answered twice")
            raw = clean_cell(item.get("choice", ""))
            entry = {"decision": raw, "reason": clean_cell(item.get("reason", ""))}
            try:
                entry["decision"] = parse(raw, row)
            except ValueError as e:
                entry["invalid"] = str(e)
            out[row_key] = entry
        missing = [k for k in needed if k not in out]
        if missing:
            raise ValueError(f"no choice for {missing}")
        return out

    return check


def split_propose(
    batch: int, todos_dir: Path, cache_dir: Path, guide_path: Path = DEFAULT_GUIDE,
    engine: str = "codex", again: bool = False, posts_dir: Path = DEFAULT_POSTS_DIR,
    tags_path: Path = DEFAULT_TAGS_PATH,
) -> Path:
    """The model round's per-paper choices, once the reviewer agent is done."""
    state_path, agent_path, review_path = split_paths(todos_dir, batch)
    if again:
        _restart_model_round(state_path, json.loads(state_path.read_text(encoding="utf-8")), review_path)
    state = _load_state(state_path, "exported")
    if not agent_path.exists():
        raise ReviewError(f"{agent_path.name} is missing")
    rows = _check_agent_tsv(state, agent_path, SPLIT_INPUT_COLUMNS, split_key)
    _reviewer_done(rows, "agent_choice", split_key)
    rules = guide_split_rules(guide_path)
    _model_round(
        state_path, state, key=split_key, label=f"tag_review_{batch:02d}_split",
        chunk_size=CODEX_CHUNK["split"] if engine == "codex" else SPLIT_CHUNK,
        build_messages=lambda chunk: _split_messages(chunk, rules),
        make_validator=_choice_validator,
        describe=lambda key: "paper {} ({})".format(*key.split("|", 1)),
        hint="Every choice must be one or more of that paper's candidates joined by \" + \", or drop.",
        engine=make_engine(engine, cache_dir, f"{batch:02d}-split", "split", f"offlist-tag-review-{batch:02d}",
                           posts_dir, tags_path),
    )
    return state_path


def split_merge(batch: int, todos_dir: Path) -> tuple[Path, Counter]:
    """Compare both rounds' per-paper choices and write the review table, conflicts first."""
    state_path, agent_path, review_path = split_paths(todos_dir, batch)
    state = _load_state(state_path, "proposed")
    rows = _check_agent_tsv(state, agent_path, SPLIT_INPUT_COLUMNS, split_key)
    errors, merged = [], []
    for row, inputs in zip(rows, state["rows"]):
        key = split_key(inputs)
        try:
            agent = parse_choice(row.get("agent_choice", ""), inputs["candidates"].split(f" {OR_SEP} "))
        except ValueError as e:
            errors.append(f"{inputs['paper']} ({inputs['tag']}): {e}")
            continue
        model = state["model"]["decisions"][key]
        agree = "invalid" not in model and agent == model["decision"]
        model_choice, model_reason = model["decision"], model["reason"]
        if "invalid" in model:
            model_choice, model_reason = f"(invalid) {model_choice}", f"{model_reason}（无效：{model['invalid']}）"
        merged.append({
            **inputs, "status": "agree" if agree else "conflict",
            "model_choice": model_choice, "model_reason": model_reason,
            "agent_choice": agent, "agent_reason": row.get("agent_reason", ""),
            "suggestion": agent if agree else "",
        })
    if errors:
        raise ReviewError(
            f"{agent_path.name} has {len(errors)} invalid choice(s); send them back to the reviewer agent:\n"
            + "\n".join(f"  {e}" for e in errors)
        )
    merged.sort(key=lambda r: r["status"] != "conflict")
    _write_tsv(review_path, SPLIT_REVIEW_COLUMNS, merged)
    state["status"] = "merged"
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return review_path, Counter(r["status"] for r in merged)


def _split_candidates(tags_path: Path, batch: int) -> dict[str, list[str]]:
    """Current candidates of the batch's split names, from tag_decisions.json."""
    path = tags_path.with_name(DECISIONS_NAME)
    decided = json.loads(path.read_text(encoding="utf-8")).get("decisions", {}) if path.exists() else {}
    return {
        name: [t.strip() for t in d["decision"].split(":", 1)[1].split(OR_SEP)]
        for name, d in decided.items()
        if d.get("batch") == batch and d["decision"].startswith("split:")
    }


def _pending_split_keys(tags_path: Path, batch: int) -> set[str]:
    path = tags_path.with_name(DECISIONS_NAME)
    decided = json.loads(path.read_text(encoding="utf-8")).get("decisions", {}) if path.exists() else {}
    return {
        f"{paper}|{name}"
        for name, d in decided.items() if d.get("batch") == batch
        for paper in d.get("pending_papers", [])
    }


def plan_split_apply(
    batch: int, posts_dir: Path, tags_path: Path, todos_dir: Path, date: str, pending_only: bool = False,
) -> Applied:
    """Work out the per-paper rewrites of a reviewed split table without writing anything.

    pending_only takes, from a table already applied, only the papers left blank then.
    """
    state_path, _, review_path = split_paths(todos_dir, batch)
    _load_state(state_path, "applied" if pending_only else "merged")
    rows = _read_tsv(review_path)
    if pending_only:
        keys = _pending_split_keys(tags_path, batch)
        if not keys:
            raise ReviewError(f"batch {batch:02d} has no papers left pending")
        rows = [r for r in rows if split_key(r) in keys]
    candidates = _split_candidates(tags_path, batch)
    errors, choices, pending = [], {}, []
    for row in rows:
        value = row.get("decision", "").strip()
        if value.lower() == "ok":
            value = row.get("suggestion", "")
            if not value:
                errors.append(f"{row['paper']} ({row['tag']}): ok, but the two rounds disagree")
                continue
        if not value:
            pending.append(split_key(row))
            continue
        if row["tag"] not in candidates:
            errors.append(f"{row['paper']}: {row['tag']!r} is not a split name of batch {batch:02d}")
            continue
        try:
            choices[split_key(row)] = parse_choice(value, candidates[row["tag"]])
        except ValueError as e:
            errors.append(f"{row['paper']} ({row['tag']}): {e}")
    if errors:
        raise ReviewError(f"{len(errors)} invalid choice(s):\n" + "\n".join(f"  {e}" for e in errors))
    names = {tag_dedupe_key(n): n for n in candidates}
    listed = {tag_dedupe_key(t) for t in arxiv_daily.load_tags(tags_path)}
    events, posts, fallback = [], {}, []
    for path in sorted(posts_dir.glob("*.md")):
        if not arxiv_daily._POST_NAME_RE.match(path.name):
            continue
        old = path.read_text(encoding="utf-8")
        lines, paper, changed = old.split("\n"), "", False
        for i, line in enumerate(lines):
            if a := _ARXIV_RE.match(line):
                paper = a.group(1)
            elif line.startswith(_TAGS_PREFIX):
                tags_before = [t.strip() for t in line[len(_TAGS_PREFIX):].split(",") if t.strip()]
                plan = {}
                for tag in tags_before:
                    name = names.get(tag_dedupe_key(tag))
                    choice = choices.get(f"{paper}|{name}") if name else None
                    if choice == "drop":
                        plan[tag_dedupe_key(tag)] = ("drop", [])
                    elif choice:
                        plan[tag_dedupe_key(tag)] = ("split", choice.split(f" {AND_SEP} "))
                after, steps, blocked = _rewrite_tags(tags_before, plan, listed)
                fallback += [{"post": path.name, "paper": paper, "tag": t} for t in blocked]
                for tag, _, targets, before, after_step in steps:
                    events.append({
                        "event": "rewrite", "date": date, "batch": batch, "post": path.name, "paper": paper,
                        "from": tag, "decision": "split", "to": targets, "before": before, "after": after_step,
                    })
                if after != tags_before:
                    lines[i], changed = _TAGS_PREFIX + ", ".join(after), True
        if changed:
            new = arxiv_daily.rebuild_tag_overview("\n".join(lines))
            _check_changed_lines(path.name, old, new)
            posts[path.name] = new
    counts = Counter("drop" if c == "drop" else "several" if f" {AND_SEP} " in c else "one" for c in choices.values())
    return Applied([], {}, events, posts, fallback, [], pending, counts)


def split_apply(
    batch: int, posts_dir: Path, tags_path: Path, todos_dir: Path, date: str, dry_run: bool = False,
    pending_only: bool = False,
) -> Applied:
    """Step 7: rewrite each paper's split name as chosen, and record it.

    A paper left blank keeps the name; its split name stays pending with the paper listed,
    until pending_only applies the decisions filled in later.
    """
    result = plan_split_apply(batch, posts_dir, tags_path, todos_dir, date, pending_only)
    if dry_run:
        return result
    state_path, _, review_path = split_paths(todos_dir, batch)
    state = _load_state(state_path, "applied" if pending_only else "merged")
    now, source = datetime.now(OUTPUT_TZ).isoformat(timespec="seconds"), _site_path(review_path)
    for name, text in result.posts.items():
        (posts_dir / name).write_text(text, encoding="utf-8")
    decisions_path = tags_path.with_name(DECISIONS_NAME)
    record = json.loads(decisions_path.read_text(encoding="utf-8"))
    names = _split_candidates(tags_path, batch)
    if pending_only:
        names = {n for n in names if record["decisions"][n].get("pending_papers")}
    for name in names:
        entry = record["decisions"][name]
        left = sorted(k.split("|", 1)[0] for k in result.pending if k.split("|", 1)[1] == name)
        entry["split_source"] = source
        if left:
            entry["status"], entry["pending_papers"] = "split pending", left
        else:
            entry["status"] = "split done"
            entry.pop("pending_papers", None)
    record.setdefault("reviews", []).append({
        "batch": batch, "kind": "split", "applied_at": now, "source": source, "counts": dict(result.counts),
        "rewrites": len(result.events), "posts": len(result.posts), "drop_blocked": result.fallback,
        "pending": result.pending, **({"pending_only": True} if pending_only else {}),
    })
    decisions_path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    arxiv_daily.append_tag_log(tags_path, result.events)
    run = {"at": now, "rewrites": len(result.events), "posts": len(result.posts)}
    if pending_only:
        state.setdefault("applied_later", []).append(run)
    else:
        state["status"], state["applied"] = "applied", run
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


# ---------------------------------------------------------------------------
# Drops left undone because the paper would have kept no listed tag
# ---------------------------------------------------------------------------

RETRY_KIND = "drop-retry"


def blocked_drops(record: dict) -> list[dict]:
    """The drops apply and split-apply left undone that no retry has settled since.

    Each is the blocked {"post", "paper", "tag"} plus the "batch" and "kind" ("split"
    for a per-paper drop) of the review that left it.
    """
    retries = [r for r in record.get("reviews", []) if r.get("kind") == RETRY_KIND]
    settled = {(d["post"], d["paper"], d["tag"]) for r in retries for d in [*r.get("done", []), *r.get("gone", [])]}
    out, seen = [], set()
    for review in record.get("reviews", []):
        if review.get("kind") == RETRY_KIND:
            continue
        for b in review.get("drop_blocked") or []:
            key = (b["post"], b["paper"], b["tag"])
            if key not in settled and key not in seen:
                seen.add(key)
                out.append({**b, "batch": review.get("batch"), "kind": review.get("kind", "name")})
    return out


@dataclass
class Retried:
    """What retry_drops did, or would do with dry_run."""
    events: list[dict]
    posts: dict[str, str]
    done: list[dict]
    still: list[dict]
    gone: list[dict]


def plan_retry_drops(posts_dir: Path, tags_path: Path, date: str) -> Retried:
    """Work out which undone drops can be done now, without writing anything.

    A drop is done once the paper keeps another listed tag, which a later batch may have
    given it; it stays blocked otherwise. One whose name is no longer on the paper is gone.
    """
    record = json.loads(tags_path.with_name(DECISIONS_NAME).read_text(encoding="utf-8"))
    pending = blocked_drops(record)
    decided = {tag_dedupe_key(name): d["decision"] for name, d in record.get("decisions", {}).items()}
    changed = [
        f"{b['paper']} ({b['tag']}): now {decided.get(tag_dedupe_key(b['tag']), 'undecided')!r}"
        for b in pending
        if not decided.get(tag_dedupe_key(b["tag"]), "").startswith("split:" if b["kind"] == "split" else "drop")
    ]
    if changed:
        raise ReviewError(f"{len(changed)} undone drop(s) whose name is no longer decided so:\n"
                          + "\n".join(f"  {c}" for c in changed))
    listed = {tag_dedupe_key(t) for t in arxiv_daily.load_tags(tags_path)}
    by_post: dict[str, dict[tuple[str, str], dict]] = {}
    for b in pending:
        by_post.setdefault(b["post"], {})[(b["paper"], tag_dedupe_key(b["tag"]))] = b
    events, posts, done, still, gone = [], {}, [], [], []
    for post, wanted in sorted(by_post.items()):
        path = posts_dir / post
        old = path.read_text(encoding="utf-8") if path.exists() else ""
        lines, paper, seen = old.split("\n"), "", set()
        for i, line in enumerate(lines):
            if a := _ARXIV_RE.match(line):
                paper = a.group(1)
            elif line.startswith(_TAGS_PREFIX):
                tags_before = [t.strip() for t in line[len(_TAGS_PREFIX):].split(",") if t.strip()]
                plan = {key: ("drop", []) for (p, key) in wanted if p == paper}
                if not plan:
                    continue
                after, steps, blocked = _rewrite_tags(tags_before, plan, listed)
                for tag, _, _, before, after_step in steps:
                    b = wanted[(paper, tag_dedupe_key(tag))]
                    events.append({
                        "event": "rewrite", "date": date, "batch": b["batch"], "post": post, "paper": paper,
                        "from": tag, "decision": "split" if b["kind"] == "split" else "drop", "to": [],
                        "before": before, "after": after_step,
                    })
                    done.append(b)
                    seen.add((paper, tag_dedupe_key(tag)))
                for tag in blocked:
                    still.append(wanted[(paper, tag_dedupe_key(tag))])
                    seen.add((paper, tag_dedupe_key(tag)))
                if after != tags_before:
                    lines[i] = _TAGS_PREFIX + ", ".join(after)
        gone += [b for key, b in wanted.items() if key not in seen]
        new = "\n".join(lines)
        if new != old:
            new = arxiv_daily.rebuild_tag_overview(new)
            _check_changed_lines(post, old, new)
            posts[post] = new
    def strip(found: list[dict]) -> list[dict]:
        return [{k: b[k] for k in ("post", "paper", "tag", "batch")} for b in found]

    return Retried(events, posts, strip(done), strip(still), strip(gone))


def retry_drops(posts_dir: Path, tags_path: Path, date: str, dry_run: bool = False) -> Retried:
    """Do the undone drops whose paper now keeps a listed tag, and record it.

    The rewrites keep the batch of the review that left them undone. A retry that does
    nothing writes nothing; the drops still blocked wait for the next one.
    """
    result = plan_retry_drops(posts_dir, tags_path, date)
    if dry_run or not (result.done or result.gone):
        return result
    for name, text in result.posts.items():
        (posts_dir / name).write_text(text, encoding="utf-8")
    decisions_path = tags_path.with_name(DECISIONS_NAME)
    record = json.loads(decisions_path.read_text(encoding="utf-8"))
    record.setdefault("reviews", []).append({
        "kind": RETRY_KIND, "applied_at": datetime.now(OUTPUT_TZ).isoformat(timespec="seconds"), "date": date,
        "rewrites": len(result.events), "posts": len(result.posts),
        "done": result.done, "gone": result.gone, "still_blocked": result.still,
    })
    decisions_path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    arxiv_daily.append_tag_log(tags_path, result.events)
    return result


# ---------------------------------------------------------------------------
# Step 8: papers left without a listed tag get one added
# ---------------------------------------------------------------------------

FALLBACK_GLOB = "*-fallback-review.json"
FALLBACK_KIND = "fallback"
# Papers per model call with --engine pipeline; each comes with its abstract.
FALLBACK_CHUNK = 10
# As the daily prompt: a paper gets at most this many tags from one decision.
FALLBACK_MAX_TAGS = 2
NONE_CHOICE = "none"
DEFAULT_PAGES_DIR = Path.home() / ".cache" / "arxiv-update" / "pages"
FALLBACK_INPUT_COLUMNS = ["paper", "posts", "title", "subjects", "tags", "abstract", "comments"]
FALLBACK_AGENT_COLUMNS = [*FALLBACK_INPUT_COLUMNS, "agent_choice", "agent_reason"]
FALLBACK_REVIEW_COLUMNS = [
    "paper", "status", "model_choice", "agent_choice", "suggestion", "decision", "notes",
    "model_reason", "agent_reason", "title", "subjects", "tags", "posts", "abstract", "comments",
]


def fallback_key(row: dict) -> str:
    return row["paper"]


def parse_fallback_choice(value: str, listed_index: dict[str, str]) -> str:
    """Normalize a fallback choice: "none", or one or two listed tags joined by " + ", sorted."""
    v = value.strip()
    if v.lower() == NONE_CHOICE:
        return NONE_CHOICE
    if OR_SEP in v:
        raise ValueError(f"{value!r}: join tags with {AND_SEP}, or choose none")
    chosen: list[str] = []
    for part in v.split(AND_SEP):
        if not part.strip():
            raise ValueError(f"{value!r} has an empty choice")
        tag = listed_index.get(tag_dedupe_key(part))
        if tag is None:
            raise ValueError(f"{part.strip()!r} is not in data/tags.json")
        if tag not in chosen:
            chosen.append(tag)
    if len(chosen) > FALLBACK_MAX_TAGS:
        raise ValueError(f"{value!r}: at most {FALLBACK_MAX_TAGS} tags")
    return f" {AND_SEP} ".join(sorted(chosen, key=str.casefold))


def fallback_paths(todos_dir: Path) -> tuple[Path, Path, Path]:
    """The latest fallback review: the one export, propose, merge and apply work on."""
    found = sorted(todos_dir.glob(FALLBACK_GLOB))
    if not found:
        raise ReviewError(f"no fallback review in {todos_dir}; run fallback-export first")
    state = found[-1]
    stem = state.name[: -len(".json")]
    return state, state.with_name(stem + ".agent.tsv"), state.with_name(stem + ".tsv")


def fallback_nones(record: dict) -> set[str]:
    """Papers an applied fallback review decided to leave without a listed tag."""
    return {p for r in record.get("reviews", []) if r.get("kind") == FALLBACK_KIND for p in r.get("none", [])}


def _listing_papers(pages_dir: Path, post: str, cache: dict) -> dict[str, dict]:
    """The papers of the saved listing page a post was made from, by arXiv id."""
    m = arxiv_daily._POST_NAME_RE.match(post)
    path = pages_dir / m.group(2) / f"{m.group(1)}.html"
    if path not in cache:
        cache[path] = {}
        if path.exists():
            data = arxiv_daily.parse_html(path.read_text(encoding="utf-8"), m.group(2))
            cache[path] = {p["id"]: p for s in data["sections"] for p in s["papers"]}
    return cache[path]


def fallback_export(posts_dir: Path, tags_path: Path, todos_dir: Path, pages_dir: Path, date: str) -> tuple[Path, Path]:
    """One row per paper without a listed tag, except those a fallback review left as none."""
    found_states = sorted(todos_dir.glob(FALLBACK_GLOB))
    if found_states and json.loads(found_states[-1].read_text(encoding="utf-8")).get("status") != "applied":
        raise ReviewError(f"{found_states[-1].name} is not applied yet")
    decisions_path = tags_path.with_name(DECISIONS_NAME)
    record = json.loads(decisions_path.read_text(encoding="utf-8")) if decisions_path.exists() else {}
    decided = {tag_dedupe_key(n): d["decision"] for n, d in record.get("decisions", {}).items()}
    blocked = {(b["post"], b["paper"], tag_dedupe_key(b["tag"])) for b in blocked_drops(record)}
    skip = fallback_nones(record)
    listed = {tag_dedupe_key(t) for t in arxiv_daily.load_tags(tags_path)}

    def status(post: str, paper: str, tag: str) -> str:
        key = tag_dedupe_key(tag)
        if (post, paper, key) in blocked:
            return "drop 未执行"
        d = decided.get(key)
        return "未决定" if d is None else d.split(":", 1)[0]

    found: dict[str, dict] = {}
    for post, paper, title, tags, summary in _scan_papers(posts_dir):
        if paper in skip or any(tag_dedupe_key(t) in listed for t in tags):
            continue
        row = found.setdefault(paper, {"paper": paper, "posts": [], "by_post": {}})
        row["posts"].append(post)
        row["by_post"][post] = ", ".join(f"{t} ({status(post, paper, t)})" for t in tags)
        row.update(title=title, summary=summary)     # the latest post's
    if not found:
        raise ReviewError("every paper has a listed tag, or a fallback review left it without one")
    pages: dict = {}
    rows = []
    for row in sorted(found.values(), key=lambda r: (r["posts"][0], r["paper"])):
        by_post, summary = row.pop("by_post"), row.pop("summary")
        tags_text = set(by_post.values())
        row["tags"] = by_post[row["posts"][0]] if len(tags_text) == 1 else "; ".join(
            f"{post}: {text}" for post, text in by_post.items())
        listing = next((p for post in reversed(row["posts"])
                        if (p := _listing_papers(pages_dir, post, pages).get(row["paper"]))), None)
        if listing:
            row.update(subjects=listing.get("subjects", ""), abstract=listing.get("abstract", ""),
                       comments=listing.get("comments", ""))
        else:
            row.update(subjects="", comments="", abstract=f"（没有保存的列表页，post 里的摘要：{summary}）")
        row["posts"] = ", ".join(row["posts"])
        rows.append({c: clean_cell(row.get(c, "")) for c in FALLBACK_INPUT_COLUMNS})
    stem = f"{date}-fallback-review"
    state_path, agent_path = todos_dir / f"{stem}.json", todos_dir / f"{stem}.agent.tsv"
    if state_path.exists():
        raise ReviewError(f"{state_path.name} already exists")
    state = {"kind": FALLBACK_KIND, "created": date, "status": "exported", "rows": rows}
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _write_tsv(agent_path, FALLBACK_AGENT_COLUMNS, rows)
    return state_path, agent_path


def guide_fallback_rules(guide_path: Path) -> str:
    """Section 12 of the reviewer guide: what to add to a paper without a listed tag."""
    text = guide_path.read_text(encoding="utf-8")
    m = re.search(r"^## 12\. .*?(?=^## 13\. )", text, re.MULTILINE | re.DOTALL)
    if not m:
        raise ReviewError(f"{guide_path} has no section 12 followed by a section 13")
    return m.group(0).strip()


def _fallback_messages(rows: list[dict], tags: list[str], rules: str) -> list[dict]:
    blocks = []
    for i, r in enumerate(rows, start=1):
        lines = [f"[{i}] paper: {r['paper']} (posts: {r['posts']})", f"title: {r['title']}",
                 f"subjects: {r['subjects']}", f"current tags: {r['tags']}", f"abstract: {r['abstract']}"]
        if r.get("comments"):
            lines.append(f"comments: {r['comments']}")
        blocks.append("\n".join(lines))
    content = f"""A daily arXiv digest gives each paper 1-3 tags so readers can skip or keep papers and browse tag pages across all dates. Tag pages only cover the tags in the tag list below. The papers below have no tag from that list. For each paper, choose listed tags to add, or none.

Decide with the rules of the reviewer guide below (section 12, in Chinese). Another reviewer decides the same papers independently with the same rules.

{rules}

Tag list: {", ".join(tags)}

Papers:

{chr(10).join(blocks)}

Return strict JSON with exactly one object per paper, "row" being its number above, "choice" one listed tag, two joined by " + ", or "none":
{{"choices": [{{"row": 1, "choice": "<choice>", "reason": "<one sentence in Chinese: what the paper is about and why this choice>"}}]}}"""
    return [
        {"role": "system", "content": "You review the tags of a research paper digest. Output valid JSON only, no markdown fences."},
        {"role": "user", "content": content},
    ]


def fallback_propose(
    todos_dir: Path, cache_dir: Path, guide_path: Path = DEFAULT_GUIDE, engine: str = "codex", again: bool = False,
    posts_dir: Path = DEFAULT_POSTS_DIR, tags_path: Path = DEFAULT_TAGS_PATH,
) -> Path:
    """The model round's choices for the papers without a listed tag, once the reviewer agent is done."""
    state_path, agent_path, review_path = fallback_paths(todos_dir)
    if again:
        _restart_model_round(state_path, json.loads(state_path.read_text(encoding="utf-8")), review_path)
    state = _load_state(state_path, "exported")
    if not agent_path.exists():
        raise ReviewError(f"{agent_path.name} is missing")
    rows = _check_agent_tsv(state, agent_path, FALLBACK_INPUT_COLUMNS, fallback_key)
    _reviewer_done(rows, "agent_choice", fallback_key)
    rules = guide_fallback_rules(guide_path)
    tags, index = _tag_list(tags_path)
    _model_round(
        state_path, state, key=fallback_key, label=f"tag_review_fallback_{state['created']}",
        chunk_size=CODEX_CHUNK["fallback"] if engine == "codex" else FALLBACK_CHUNK,
        build_messages=lambda chunk: _fallback_messages(chunk, tags, rules),
        make_validator=lambda chunk, required=None: _choice_validator(
            chunk, required, key=fallback_key, parse=lambda raw, row: parse_fallback_choice(raw, index)),
        describe=lambda key: f"paper {key}",
        hint=f"Every choice must be one listed tag, two joined by \" {AND_SEP} \", or none.",
        engine=make_engine(engine, cache_dir, f"fallback-{state['created']}", "split", "fallback-review",
                           posts_dir, tags_path),
    )
    return state_path


def fallback_merge(tags_path: Path, todos_dir: Path) -> tuple[Path, Counter]:
    """Compare both rounds' choices and write the review table, conflicts first."""
    state_path, agent_path, review_path = fallback_paths(todos_dir)
    state = _load_state(state_path, "proposed")
    rows = _check_agent_tsv(state, agent_path, FALLBACK_INPUT_COLUMNS, fallback_key)
    index = _listed_index(tags_path)
    errors, merged = [], []
    for row, inputs in zip(rows, state["rows"]):
        try:
            agent = parse_fallback_choice(row.get("agent_choice", ""), index)
        except ValueError as e:
            errors.append(f"{inputs['paper']}: {e}")
            continue
        model = state["model"]["decisions"][fallback_key(inputs)]
        agree = "invalid" not in model and agent == model["decision"]
        model_choice, model_reason = model["decision"], model["reason"]
        if "invalid" in model:
            model_choice, model_reason = f"(invalid) {model_choice}", f"{model_reason}（无效：{model['invalid']}）"
        merged.append({
            **inputs, "status": "agree" if agree else "conflict",
            "model_choice": model_choice, "model_reason": model_reason,
            "agent_choice": agent, "agent_reason": row.get("agent_reason", ""),
            "suggestion": agent if agree else "",
        })
    if errors:
        raise ReviewError(
            f"{agent_path.name} has {len(errors)} invalid choice(s); send them back to the reviewer agent:\n"
            + "\n".join(f"  {e}" for e in errors)
        )
    merged.sort(key=lambda r: r["status"] != "conflict")
    _write_tsv(review_path, FALLBACK_REVIEW_COLUMNS, merged)
    state["status"] = "merged"
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return review_path, Counter(r["status"] for r in merged)


@dataclass
class FallbackApplied:
    """What fallback_apply did, or would do with dry_run."""
    events: list[dict]
    posts: dict[str, str]
    added: dict[str, list[str]]
    none: list[str]
    pending: list[str]
    counts: Counter


def plan_fallback_apply(posts_dir: Path, tags_path: Path, todos_dir: Path, date: str) -> FallbackApplied:
    """Work out which tags the reviewed fallback table adds where, without writing anything."""
    state_path, _, review_path = fallback_paths(todos_dir)
    state = _load_state(state_path, "merged")
    rows = _read_tsv(review_path)
    if sorted(map(fallback_key, rows)) != sorted(map(fallback_key, state["rows"])):
        raise ReviewError(f"{review_path.name} does not have the review's papers")
    index = _listed_index(tags_path)
    errors, added, none, pending = [], {}, [], []
    for row in rows:
        value = row.get("decision", "").strip()
        if value.lower() == "ok":
            value = row.get("suggestion", "")
            if not value:
                errors.append(f"{row['paper']}: ok, but the two rounds disagree")
                continue
        if not value:
            pending.append(row["paper"])
            continue
        try:
            choice = parse_fallback_choice(value, index)
        except ValueError as e:
            errors.append(f"{row['paper']}: {e}")
            continue
        if choice == NONE_CHOICE:
            none.append(row["paper"])
        else:
            added[row["paper"]] = choice.split(f" {AND_SEP} ")
    if errors:
        raise ReviewError(f"{len(errors)} invalid choice(s):\n" + "\n".join(f"  {e}" for e in errors))
    where = {r["paper"]: set(r["posts"].split(", ")) for r in state["rows"]}
    listed = set(index)
    events, posts = [], {}
    for post in sorted({p for paper in added for p in where[paper]}):
        old = (posts_dir / post).read_text(encoding="utf-8")
        lines, paper = old.split("\n"), ""
        for i, line in enumerate(lines):
            if a := _ARXIV_RE.match(line):
                paper = a.group(1)
            elif line.startswith(_TAGS_PREFIX) and paper in added and post in where[paper]:
                before = [t.strip() for t in line[len(_TAGS_PREFIX):].split(",") if t.strip()]
                if any(tag_dedupe_key(t) in listed for t in before):
                    continue        # it got a listed tag since the export
                after = before + added[paper]
                lines[i] = _TAGS_PREFIX + ", ".join(after)
                events.append({
                    "event": "rewrite", "date": date, "batch": FALLBACK_KIND, "post": post, "paper": paper,
                    "from": None, "decision": FALLBACK_KIND, "to": added[paper], "before": before, "after": after,
                })
        new = "\n".join(lines)
        if new != old:
            new = arxiv_daily.rebuild_tag_overview(new)
            _check_changed_lines(post, old, new)
            posts[post] = new
    counts = Counter({1: "one", 2: "two"}[len(t)] for t in added.values())
    counts.update({"none": len(none)} if none else {})
    return FallbackApplied(events, posts, added, none, pending, counts)


def fallback_apply(posts_dir: Path, tags_path: Path, todos_dir: Path, date: str, dry_run: bool = False) -> FallbackApplied:
    """Add the chosen listed tags, and record the review; run retry-drops afterwards.

    Papers left blank stay as they are and come up again in the next export; papers
    decided none do not.
    """
    result = plan_fallback_apply(posts_dir, tags_path, todos_dir, date)
    if dry_run:
        return result
    state_path, _, review_path = fallback_paths(todos_dir)
    state = _load_state(state_path, "merged")
    now = datetime.now(OUTPUT_TZ).isoformat(timespec="seconds")
    for name, text in result.posts.items():
        (posts_dir / name).write_text(text, encoding="utf-8")
    decisions_path = tags_path.with_name(DECISIONS_NAME)
    record = json.loads(decisions_path.read_text(encoding="utf-8"))
    record.setdefault("reviews", []).append({
        "kind": FALLBACK_KIND, "applied_at": now, "date": date, "source": _site_path(review_path),
        "counts": dict(result.counts), "rewrites": len(result.events), "posts": len(result.posts),
        "added": result.added, "none": result.none, "pending": result.pending,
    })
    decisions_path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    arxiv_daily.append_tag_log(tags_path, result.events)
    state["status"], state["applied"] = "applied", {"at": now, "rewrites": len(result.events), "posts": len(result.posts)}
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


# ---------------------------------------------------------------------------
# Mapping tidy-up: which semantic merges stay runtime aliases
# ---------------------------------------------------------------------------

MAPPING_GLOB = "*-mapping-review.json"
MAPPING_CHUNK = 30
MAPPING_INPUT_COLUMNS = ["old", "target", "target_listed", "merged_as", "prior", "model_outputs_since_0910"]
MAPPING_AGENT_COLUMNS = [*MAPPING_INPUT_COLUMNS, "agent_decision", "agent_reason"]
MAPPING_REVIEW_COLUMNS = [
    "old", "target", "status", "model_decision", "agent_decision", "suggestion", "decision", "notes",
    "model_reason", "agent_reason", "target_listed", "merged_as", "prior", "model_outputs_since_0910",
]
_MERGED_AS = {
    "family": "family（细分方向并入大类）",
    "prefix": "prefix（去掉名字里的修饰）",
    "review": "review（复核时改并到这里）",
}


def guide_mapping_rules(guide_path: Path) -> str:
    """Section 10 of the reviewer guide: alias or map for an earlier merge."""
    text = guide_path.read_text(encoding="utf-8")
    m = re.search(r"^## 10\. .*?(?=^## 11\. )", text, re.MULTILINE | re.DOTALL)
    if not m:
        raise ReviewError(f"{guide_path} has no section 10 followed by a section 11")
    return m.group(0).strip()


def mapping_paths(todos_dir: Path) -> tuple[Path, Path, Path]:
    found = sorted(todos_dir.glob(MAPPING_GLOB))
    if not found:
        raise ReviewError(f"no mapping review in {todos_dir}; run mapping-export first")
    state = found[0]
    stem = state.name[: -len(".json")]
    return state, state.with_name(stem + ".agent.tsv"), state.with_name(stem + ".tsv")


def mapping_candidates(tags_path: Path, todos_dir: Path) -> tuple[list[dict], dict[str, list[str]]]:
    """The semantic merges to review, and the entries the tidy-up removes or keeps without review."""
    data = json.loads(tags_path.with_name("tag_mapping.json").read_text(encoding="utf-8"))
    listed = {tag_dedupe_key(t) for t in arxiv_daily.load_tags(tags_path)}
    decisions_path = tags_path.with_name(DECISIONS_NAME)
    decided = json.loads(decisions_path.read_text(encoding="utf-8")).get("decisions", {}) if decisions_path.exists() else {}
    aliases = {n for n, d in decided.items() if d["decision"].startswith("alias:")}
    merges = {r["old"]: r for r in _read_tsv(todos_dir / MERGE_REVIEW)} if (todos_dir / MERGE_REVIEW).exists() else {}
    prune = {r["tag"]: r for r in _read_tsv(todos_dir / PRUNE_REVIEW)} if (todos_dir / PRUNE_REVIEW).exists() else {}
    other = {"identity": [], "spelling": [], "decided_alias": [], "kept_without_review": []}
    rows = []
    for old, target in data.get("mapping", {}).items():
        reason = data.get("reason", {}).get(old, "")
        if old == target:
            other["identity"].append(old)
        elif tag_dedupe_key(old) == tag_dedupe_key(target) and tag_dedupe_key(target) in listed:
            other["spelling"].append(old)
        elif old in aliases:
            other["decided_alias"].append(old)
        elif reason == "spelling":
            other["kept_without_review"].append(old)   # BIM: an abbreviation, decided 2026-11-24
        else:
            prior = ""
            if old in merges:
                prior = f"2026-11-27/28 合并复核：{merges[old].get('decision', '')}"
            elif old in prune:
                prior = f"2026-11-28 剪枝复核 notes：{prune[old].get('notes', '')}"
            rows.append({
                "old": old, "target": target,
                "target_listed": "yes" if tag_dedupe_key(target) in listed else "no",
                "merged_as": _MERGED_AS.get(reason, reason), "prior": prior,
                "model_outputs_since_0910": merges.get(old, {}).get("model_uses_since_0910", ""),
            })
    return rows, other


def mapping_export(tags_path: Path, todos_dir: Path, date: str) -> tuple[Path, Path]:
    if sorted(todos_dir.glob(MAPPING_GLOB)):
        raise ReviewError("the mapping review already exists")
    rows, other = mapping_candidates(tags_path, todos_dir)
    stem = f"{date}-mapping-review"
    state_path, agent_path = todos_dir / f"{stem}.json", todos_dir / f"{stem}.agent.tsv"
    state = {"kind": "mapping", "created": date, "status": "exported", "rows": rows,
             "without_review": {k: sorted(v) for k, v in other.items() if k != "identity"},
             "identity_entries": len(other["identity"])}
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _write_tsv(agent_path, MAPPING_AGENT_COLUMNS, rows)
    return state_path, agent_path


def parse_mapping_decision(value: str, row: dict) -> str:
    v = value.strip().lower()
    if v not in ("alias", "map"):
        raise ValueError(f"{value!r} is not alias or map")
    if v == "alias" and row["target_listed"] != "yes":
        raise ValueError(f"alias needs a listed target, and {row['target']!r} is not in data/tags.json")
    return v


def _mapping_messages(rows: list[dict], rules: str) -> list[dict]:
    blocks = [
        f"[{i}] {r['old']} -> {r['target']} (target listed: {r['target_listed']}; merged as: {r['merged_as']}; "
        f"model outputs of the old name since 2026-09-10: {r['model_outputs_since_0910'] or 'unknown'})"
        + (f"\n    site owner's earlier decision: {r['prior']}" if r["prior"] else "")
        for i, r in enumerate(rows, start=1)
    ]
    content = f"""A daily arXiv digest gives each paper tags from a tag list. Each line below is an earlier merge: papers tagged with the old name were rewritten to the target. Decide whether the model's future output of the old name is also renamed to the target at runtime ("alias"), or not ("map").

Decide with the rules of the reviewer guide below (section 10, in Chinese). Another reviewer decides the same merges independently with the same rules.

{rules}

Merges:

{chr(10).join(blocks)}

Return strict JSON with exactly one object per merge, "row" being its number above:
{{"decisions": [{{"row": 1, "decision": "alias | map", "reason": "<one sentence in Chinese>"}}]}}"""
    return [
        {"role": "system", "content": "You review the tags of a research paper digest. Output valid JSON only, no markdown fences."},
        {"role": "user", "content": content},
    ]


def _mapping_validator(rows: list[dict], required: list[dict] | None = None):
    needed = [r["old"] for r in (rows if required is None else required)]

    def check(result: object) -> dict:
        items = result.get("decisions") if isinstance(result, dict) else None
        if not isinstance(items, list):
            raise ValueError("response has no 'decisions' list")
        out: dict[str, dict] = {}
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("a decision is not an object")
            try:
                row = rows[int(item.get("row")) - 1]
            except (TypeError, ValueError, IndexError):
                raise ValueError(f"unknown row {item.get('row')!r}") from None
            if row["old"] in out:
                raise ValueError(f"row {item.get('row')} answered twice")
            raw = clean_cell(item.get("decision", ""))
            entry = {"decision": raw, "reason": clean_cell(item.get("reason", ""))}
            try:
                entry["decision"] = parse_mapping_decision(raw, row)
            except ValueError as e:
                entry["invalid"] = str(e)
            out[row["old"]] = entry
        missing = [n for n in needed if n not in out]
        if missing:
            raise ValueError(f"no decision for {missing}")
        return out

    return check


def mapping_propose(
    todos_dir: Path, cache_dir: Path, guide_path: Path = DEFAULT_GUIDE, engine: str = "codex", again: bool = False,
    posts_dir: Path = DEFAULT_POSTS_DIR, tags_path: Path = DEFAULT_TAGS_PATH,
) -> Path:
    state_path, agent_path, review_path = mapping_paths(todos_dir)
    if again:
        _restart_model_round(state_path, json.loads(state_path.read_text(encoding="utf-8")), review_path)
    state = _load_state(state_path, "exported")
    if not agent_path.exists():
        raise ReviewError(f"{agent_path.name} is missing")
    key = lambda r: r["old"]  # noqa: E731
    _reviewer_done(_check_agent_tsv(state, agent_path, MAPPING_INPUT_COLUMNS, key), "agent_decision", key)
    rules = guide_mapping_rules(guide_path)
    _model_round(
        state_path, state, key=key, label="tag_review_mapping",
        chunk_size=CODEX_CHUNK["mapping"] if engine == "codex" else MAPPING_CHUNK,
        build_messages=lambda chunk: _mapping_messages(chunk, rules), make_validator=_mapping_validator,
        describe=lambda old: old, hint="Every decision must be alias or map; alias needs a listed target.",
        engine=make_engine(engine, cache_dir, "mapping", "mapping", "mapping-review", posts_dir, tags_path),
    )
    return state_path


def mapping_merge(todos_dir: Path) -> tuple[Path, Counter]:
    state_path, agent_path, review_path = mapping_paths(todos_dir)
    state = _load_state(state_path, "proposed")
    rows = _check_agent_tsv(state, agent_path, MAPPING_INPUT_COLUMNS, lambda r: r["old"])
    errors, merged = [], []
    for row, inputs in zip(rows, state["rows"]):
        try:
            agent = parse_mapping_decision(row.get("agent_decision", ""), inputs)
        except ValueError as e:
            errors.append(f"{inputs['old']}: {e}")
            continue
        model = state["model"]["decisions"][inputs["old"]]
        agree = "invalid" not in model and agent == model["decision"]
        model_decision, model_reason = model["decision"], model["reason"]
        if "invalid" in model:
            model_decision, model_reason = f"(invalid) {model_decision}", f"{model_reason}（无效：{model['invalid']}）"
        merged.append({
            **inputs, "status": "agree" if agree else "conflict",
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
    _write_tsv(review_path, MAPPING_REVIEW_COLUMNS, merged)
    state["status"] = "merged"
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return review_path, Counter(r["status"] for r in merged)


MAPPING_NOTES = (
    "Old name -> listed tag. The daily pipeline renames these names in the model's output. "
    "Generated by pipeline/tag_review.py from the alias decisions in data/tag_decisions.json; "
    "change those, not this file."
)
# Keys of the 2026-09-10 consolidation's tag_mapping.json, gone once it is tidied up.
_LEGACY_MAPPING_KEYS = ("identity", "canonical", "aliases", "reason")


def mapping_is_tidy(tags_path: Path) -> bool:
    data = json.loads(tags_path.with_name("tag_mapping.json").read_text(encoding="utf-8"))
    return not any(k in data for k in _LEGACY_MAPPING_KEYS)


def mapping_from_decisions(record: dict) -> dict[str, str]:
    return dict(sorted(
        (name, d["decision"].split(":", 1)[1]) for name, d in record.get("decisions", {}).items()
        if d["decision"].startswith("alias:")
    ))


def write_mapping(tags_path: Path, record: dict) -> dict[str, str]:
    mapping = mapping_from_decisions(record)
    data = {"notes": MAPPING_NOTES, "mapping": mapping}
    tags_path.with_name("tag_mapping.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    return mapping


def check_mapping_change(
    old: dict[str, str], new: dict[str, str], dropped: set[str], listed: set[str],
) -> None:
    """The new mapping renames exactly as the old one, except for the names dropped on purpose.

    A spelling variant of a listed tag needs no entry: tag_dedupe_key maps it already.
    """
    problems = []
    for name, target in new.items():
        if old.get(name) != target:
            problems.append(f"{name!r} -> {target!r} is new")
        if tag_dedupe_key(target) not in listed:
            problems.append(f"{name!r} -> {target!r}: the target is not listed")
    for name, target in old.items():
        if new.get(name, name) == target or name in dropped:
            continue
        if tag_dedupe_key(name) == tag_dedupe_key(target) and tag_dedupe_key(target) in listed:
            continue
        problems.append(f"{name!r} -> {target!r} would stop being renamed")
    if problems:
        raise ReviewError("the new tag_mapping.json would change the renaming:\n" + "\n".join(f"  {p}" for p in problems))


@dataclass
class MappingApplied:
    mapping: dict[str, str]
    aliases: list[str]
    maps: list[str]
    removed: dict[str, int]


def mapping_apply(tags_path: Path, todos_dir: Path, date: str, dry_run: bool = False) -> MappingApplied:
    """Record the merge review's decisions and tidy tag_mapping.json up.

    A blank decision keeps the merge renaming as before. BIM, an abbreviation decided
    2026-11-24, is recorded as an alias too; the old file's review history moves to
    tag_decisions.json, and the rest of its 2026-09-10 structure goes.
    """
    state_path, _, review_path = mapping_paths(todos_dir)
    state = _load_state(state_path, "merged")
    rows = {r["old"]: r for r in _read_tsv(review_path)}
    errors, chosen = [], {}
    for inputs in state["rows"]:
        row = rows.get(inputs["old"], {})
        value = row.get("decision", "").strip()
        if value.lower() == "ok":
            value = row.get("suggestion", "")
            if not value:
                errors.append(f"{inputs['old']}: ok, but the two rounds disagree")
                continue
        if not value:
            # Left blank: the merge keeps renaming, unless its target has left the list.
            value = "alias" if inputs["target_listed"] == "yes" else "map"
        try:
            chosen[inputs["old"]] = parse_mapping_decision(value, inputs)
        except ValueError as e:
            errors.append(f"{inputs['old']}: {e}")
    if errors:
        raise ReviewError(f"{len(errors)} invalid decision(s):\n" + "\n".join(f"  {e}" for e in errors))
    mapping_path = tags_path.with_name("tag_mapping.json")
    old_data = json.loads(mapping_path.read_text(encoding="utf-8"))
    old = {a: b for a, b in old_data.get("mapping", {}).items() if a != b}
    decisions_path = tags_path.with_name(DECISIONS_NAME)
    record = json.loads(decisions_path.read_text(encoding="utf-8")) if decisions_path.exists() else {}
    record.setdefault("decisions", {})
    source = _site_path(review_path)
    targets = {r["old"]: r["target"] for r in state["rows"]}
    for name, d in chosen.items():
        entry = {"decision": f"{d}:{targets[name]}", "batch": "mapping", "date": date, "source": source}
        notes = rows.get(name, {}).get("notes", "")
        if not rows.get(name, {}).get("decision", "").strip():
            notes = "复核时留空，照现状保留"
        if notes:
            entry["notes"] = notes
        record["decisions"][name] = entry
    for name in state["without_review"].get("kept_without_review", []):
        record["decisions"].setdefault(name, {
            "decision": f"alias:{old[name]}", "batch": "mapping", "date": date,
            "source": "2026-11-24 fix(tags): drop Position Paper and spell out BIM (76439ee)",
            "notes": "缩写；整理 mapping 时照旧保留",
        })
    new = mapping_from_decisions(record)
    listed = {tag_dedupe_key(t) for t in arxiv_daily.load_tags(tags_path)}
    maps = sorted(n for n, d in chosen.items() if d == "map")
    check_mapping_change(old, new, set(maps), listed)
    removed = {
        "identity": sum(1 for a, b in old_data.get("mapping", {}).items() if a == b),
        "spelling": len(state["without_review"].get("spelling", [])),
        "map": len(maps),
    }
    result = MappingApplied(new, sorted(n for n, d in chosen.items() if d == "alias"), maps, removed)
    if dry_run:
        return result
    now = datetime.now(OUTPUT_TZ).isoformat(timespec="seconds")
    if "review" in old_data:
        record["earlier_reviews"] = {"moved_from": "data/tag_mapping.json review", **old_data["review"]}
    record.setdefault("reviews", []).append({
        "kind": "mapping", "applied_at": now, "source": source,
        "counts": {"alias": len(result.aliases), "map": len(maps)},
        "removed": {**removed, "spelling_names": state["without_review"].get("spelling", [])},
        "mapping_entries": len(new),
    })
    decisions_path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    write_mapping(tags_path, record)
    state["status"] = "applied"
    state["applied"] = {"at": now, "mapping_entries": len(new)}
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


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
    p = sub.add_parser("propose", help="Run the model round, after the reviewer agent is done")
    p.add_argument("--engine", choices=["codex", "pipeline"], default="codex",
                   help="Who answers: Codex in a read-only sandbox (default), or the pipeline's model API")
    p.add_argument("--again", action="store_true", help="Ask anew, keeping the earlier model round in the .json")
    p.add_argument("batch", type=int)
    p.add_argument("--cache-dir", help="Cache directory for debug output (default: ~/.cache/arxiv-update)")
    p.add_argument("--guide", default=str(DEFAULT_GUIDE), help="Reviewer guide (default: %(default)s)")
    p = sub.add_parser("merge", help="Compare both rounds and write the review table")
    p.add_argument("batch", type=int)
    p = sub.add_parser("split-export", help="Write the per-paper table of an applied batch's split names")
    p.add_argument("batch", type=int)
    p.add_argument("--date", help="Date in the file names (default: today)")
    p = sub.add_parser("split-propose", help="Run the model round per paper, after the reviewer agent")
    p.add_argument("--engine", choices=["codex", "pipeline"], default="codex",
                   help="Who answers: Codex in a read-only sandbox (default), or the pipeline's model API")
    p.add_argument("--again", action="store_true", help="Ask anew, keeping the earlier model round in the .json")
    p.add_argument("batch", type=int)
    p.add_argument("--cache-dir", help="Cache directory for debug output (default: ~/.cache/arxiv-update)")
    p.add_argument("--guide", default=str(DEFAULT_GUIDE), help="Reviewer guide (default: %(default)s)")
    p = sub.add_parser("split-merge", help="Compare both rounds per paper and write the review table")
    p.add_argument("batch", type=int)
    p = sub.add_parser("split-apply", help="Rewrite the posts as the per-paper table decides")
    p.add_argument("batch", type=int)
    p.add_argument("--date", help="Date of the rewrite events (default: today)")
    p.add_argument("--dry-run", action="store_true", help="Show what would change, write nothing")
    p.add_argument("--pending", action="store_true",
                   help="Only the papers left blank when the table was applied, decided since")
    p = sub.add_parser("mapping-export", help="Write the review of which merges stay runtime aliases")
    p.add_argument("--date", help="Date in the file names (default: today)")
    p = sub.add_parser("mapping-propose", help="Run the model round on the merges, after the reviewer")
    p.add_argument("--engine", choices=["codex", "pipeline"], default="codex",
                   help="Who answers: Codex in a read-only sandbox (default), or the pipeline's model API")
    p.add_argument("--again", action="store_true", help="Ask anew, keeping the earlier model round in the .json")
    p.add_argument("--cache-dir", help="Cache directory for debug output (default: ~/.cache/arxiv-update)")
    p.add_argument("--guide", default=str(DEFAULT_GUIDE), help="Reviewer guide (default: %(default)s)")
    sub.add_parser("mapping-merge", help="Compare both rounds on the merges and write the review table")
    p = sub.add_parser("mapping-apply", help="Record the merge decisions and tidy tag_mapping.json up")
    p.add_argument("--date", help="Date of the decisions (default: today)")
    p.add_argument("--dry-run", action="store_true", help="Show what would change, write nothing")
    p = sub.add_parser("apply", help="Add the tags and rewrite the posts of a reviewed batch")
    p.add_argument("batch", type=int)
    p.add_argument("--date", help="Date of the rewrite events (default: today)")
    p.add_argument("--dry-run", action="store_true", help="Show what would change, write nothing")
    p = sub.add_parser("retry-drops", help="Do the drops left undone, where the paper now keeps a listed tag")
    p.add_argument("--date", help="Date of the rewrite events (default: today)")
    p.add_argument("--dry-run", action="store_true", help="Show what would change, write nothing")
    p = sub.add_parser("fallback-export", help="Write the review of the papers without a listed tag")
    p.add_argument("--date", help="Date in the file names (default: today)")
    p.add_argument("--pages", default=str(DEFAULT_PAGES_DIR),
                   help="Saved listing pages, for the abstracts (default: %(default)s)")
    p = sub.add_parser("fallback-propose", help="Run the model round on those papers, after the reviewer agent")
    p.add_argument("--engine", choices=["codex", "pipeline"], default="codex",
                   help="Who answers: Codex in a read-only sandbox (default), or the pipeline's model API")
    p.add_argument("--again", action="store_true", help="Ask anew, keeping the earlier model round in the .json")
    p.add_argument("--cache-dir", help="Cache directory for debug output (default: ~/.cache/arxiv-update)")
    p.add_argument("--guide", default=str(DEFAULT_GUIDE), help="Reviewer guide (default: %(default)s)")
    sub.add_parser("fallback-merge", help="Compare both rounds on those papers and write the review table")
    p = sub.add_parser("fallback-apply", help="Add the listed tags the fallback review chose")
    p.add_argument("--date", help="Date of the rewrite events (default: today)")
    p.add_argument("--dry-run", action="store_true", help="Show what would change, write nothing")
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
            state_path = propose(args.batch, tags_path, todos_dir, cache_dir, Path(args.guide), args.engine, args.again,
                                 Path(args.posts))
            print(f"Model decisions saved in {state_path}")
        elif args.command == "split-export":
            date = args.date or datetime.now(OUTPUT_TZ).date().isoformat()
            state_path, agent_path = split_export(args.batch, Path(args.posts), tags_path, todos_dir, date)
            rows = json.loads(state_path.read_text(encoding="utf-8"))["rows"]
            print(f"{len(rows)} papers of {len({r['tag'] for r in rows})} split names")
            print(f"For the reviewer agent: {agent_path}")
        elif args.command == "split-propose":
            cache_dir = Path(args.cache_dir) if args.cache_dir else Path.home() / ".cache" / "arxiv-update"
            print(f"Model choices saved in {split_propose(args.batch, todos_dir, cache_dir, Path(args.guide), args.engine,
                                                        args.again, Path(args.posts), tags_path)}")
        elif args.command == "split-merge":
            review_path, counts = split_merge(args.batch, todos_dir)
            print(f"{counts['conflict']} conflict(s), {counts['agree']} agreed: {review_path}")
        elif args.command == "split-apply":
            date = args.date or datetime.now(OUTPUT_TZ).date().isoformat()
            r = split_apply(args.batch, Path(args.posts), tags_path, todos_dir, date, args.dry_run, args.pending)
            print(("Would apply" if args.dry_run else "Applied") + f" per-paper choices: {dict(r.counts)}")
            print(f"  {len(r.events)} rewrite(s) in {len(r.posts)} post(s)")
            print(f"  {len(r.fallback)} drop(s) not done, the paper would keep no listed tag")
            print(f"  {len(r.pending)} paper(s) left undecided")
        elif args.command == "mapping-export":
            date = args.date or datetime.now(OUTPUT_TZ).date().isoformat()
            state_path, agent_path = mapping_export(tags_path, todos_dir, date)
            state = json.loads(state_path.read_text(encoding="utf-8"))
            print(f"{len(state['rows'])} merges to review; without review: "
                  + ", ".join(f"{k} {len(v)}" for k, v in state["without_review"].items())
                  + f", identity {state['identity_entries']}")
            print(f"For the reviewer agent: {agent_path}")
        elif args.command == "mapping-propose":
            cache_dir = Path(args.cache_dir) if args.cache_dir else Path.home() / ".cache" / "arxiv-update"
            print(f"Model decisions saved in {mapping_propose(todos_dir, cache_dir, Path(args.guide), args.engine,
                                                             args.again, Path(args.posts), tags_path)}")
        elif args.command == "mapping-merge":
            review_path, counts = mapping_merge(todos_dir)
            print(f"{counts['conflict']} conflict(s), {counts['agree']} agreed: {review_path}")
        elif args.command == "mapping-apply":
            date = args.date or datetime.now(OUTPUT_TZ).date().isoformat()
            r = mapping_apply(tags_path, todos_dir, date, args.dry_run)
            print(("Would tidy" if args.dry_run else "Tidied") + f" tag_mapping.json up: {len(r.mapping)} entries left")
            print(f"  {len(r.aliases)} merge(s) stay aliases, {len(r.maps)} stop renaming at runtime")
            print(f"  removed: {r.removed['identity']} identity, {r.removed['spelling']} spelling covered by tag_dedupe_key")
        elif args.command == "retry-drops":
            date = args.date or datetime.now(OUTPUT_TZ).date().isoformat()
            r = retry_drops(Path(args.posts), tags_path, date, args.dry_run)
            print(("Would do" if args.dry_run else "Did") + f" {len(r.done)} undone drop(s) in {len(r.posts)} post(s)")
            print(f"  {len(r.still)} still blocked, the paper would keep no listed tag")
            print(f"  {len(r.gone)} no longer on the paper")
        elif args.command == "fallback-export":
            date = args.date or datetime.now(OUTPUT_TZ).date().isoformat()
            state_path, agent_path = fallback_export(Path(args.posts), tags_path, todos_dir, Path(args.pages), date)
            rows = json.loads(state_path.read_text(encoding="utf-8"))["rows"]
            print(f"{len(rows)} paper(s) without a listed tag")
            print(f"For the reviewer agent: {agent_path}")
        elif args.command == "fallback-propose":
            cache_dir = Path(args.cache_dir) if args.cache_dir else Path.home() / ".cache" / "arxiv-update"
            print(f"Model choices saved in {fallback_propose(todos_dir, cache_dir, Path(args.guide), args.engine,
                                                           args.again, Path(args.posts), tags_path)}")
        elif args.command == "fallback-merge":
            review_path, counts = fallback_merge(tags_path, todos_dir)
            print(f"{counts['conflict']} conflict(s), {counts['agree']} agreed: {review_path}")
        elif args.command == "fallback-apply":
            date = args.date or datetime.now(OUTPUT_TZ).date().isoformat()
            r = fallback_apply(Path(args.posts), tags_path, todos_dir, date, args.dry_run)
            print(("Would add" if args.dry_run else "Added") + f" listed tags: {dict(r.counts)}")
            print(f"  {len(r.events)} rewrite(s) in {len(r.posts)} post(s); {len(r.pending)} paper(s) left undecided")
            if not args.dry_run and r.events:
                print("  Next: retry-drops, for the drops these papers blocked")
        elif args.command == "merge":
            review_path, counts = merge(args.batch, tags_path, todos_dir)
            print(f"{counts['conflict']} conflict(s), {counts['agree']} agreed: {review_path}")
        else:
            date = args.date or datetime.now(OUTPUT_TZ).date().isoformat()
            r = apply(args.batch, Path(args.posts), tags_path, todos_dir, date, args.dry_run)
            print(("Would apply" if args.dry_run else "Applied") + f": {dict(r.counts)}")
            print(f"  {len(r.added)} tag(s) added to the list: {', '.join(r.added)}")
            print(f"  {len(r.events)} rewrite(s) in {len(r.posts)} post(s); {len(r.aliases)} alias(es)")
            print(f"  {len(r.fallback)} drop(s) not done, the paper would keep no listed tag")
            print(f"  {len(r.split)} split name(s) for the per-paper step; {len(r.pending)} undecided")
    except ReviewError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Tests for tag_review.py: batches of off-list tags, reviewed in independent rounds."""
import json
import subprocess
from pathlib import Path

import pytest

import arxiv_daily
import tag_review


def _post(posts, name, papers):
    """papers: (arXiv id, title, tags line)."""
    body = "".join(
        f'<h3 id="{i}">[{i}] {title}</h3>\n- **arXiv**: [{pid}](https://arxiv.org/abs/{pid})\n'
        f"- **Tags**: {tags}\n- **Summary**: s\n\n"
        for i, (pid, title, tags) in enumerate(papers, start=1)
    )
    (posts / name).write_text(body, encoding="utf-8")


@pytest.fixture
def site(tmp_path):
    posts, todos = tmp_path / "_posts", tmp_path / "todos"
    posts.mkdir()
    todos.mkdir()
    tags = tmp_path / "tags.json"
    tags.write_text(json.dumps({"tags": ["LLM Agent", "Image Generation", "Pruning"]}), encoding="utf-8")
    _post(posts, "2026-05-01-cs.AI.md", [
        ("2605.00001", "Old &amp; New", "LLM Agents, Image Synthesis"),
        ("2605.00002", "B", "Image Synthesis, Computer Vision"),
    ])
    _post(posts, "2026-06-01-cs.AI.md", [("2606.00001", "C", "image synthesis")])
    _post(posts, "2026-07-01-cs.AR.md", [("2607.00001", "D", "Image Synthesis, Pruning")])
    _post(posts, "2026-07-02-cs.AI.md", [("2607.00002", "E", "LLM Pruning")])
    (todos / tag_review.PRUNE_REVIEW).write_text(
        "tag\tdecision\tnotes\nImage Synthesis\tremove\t可用 Image Generation\nGAN\tkeep\t\n", encoding="utf-8",
    )
    (todos / tag_review.MERGE_REVIEW).write_text(
        "old\tmerged_into\tdecision\nLLM Pruning\tPruning\trevert\nKV Cache Management\tKV Cache\tkeep\n",
        encoding="utf-8",
    )
    return posts, tags, todos


def _export(site, batch=1, size=10):
    posts, tags, todos = site
    return tag_review.export(batch, size, posts, tags, todos, "2026-11-29")


def _fill_agent(agent_path, decisions):
    lines = agent_path.read_text(encoding="utf-8").splitlines()
    out = [lines[0]]
    for line in lines[1:]:
        cells = line.split("\t")
        cells[-2], cells[-1] = decisions[cells[0]], "理由"
        out.append("\t".join(cells))
    agent_path.write_text("\n".join(out) + "\n", encoding="utf-8")


def _rows(path):
    return tag_review._read_tsv(path)


def test_export_lists_unlisted_names_by_use(site):
    state_path, agent_path = _export(site)

    rows = _rows(agent_path)
    assert list(rows[0]) == tag_review.AGENT_COLUMNS
    # "LLM Agents" is a spelling of a listed tag; "image synthesis" is the same name.
    assert [r["tag"] for r in rows] == ["Image Synthesis", "Computer Vision", "LLM Pruning"]
    synth = rows[0]
    assert (synth["uses"], synth["paper_count"], synth["cs_ai"], synth["cs_ar"]) == ("4", "4", "3", "1")
    assert (synth["first_used"], synth["last_used"]) == ("2026-05-01", "2026-07-01")
    assert synth["prior"] == "2026-11-28 剪枝时从列表删除；notes：可用 Image Generation"
    assert synth["example_1"] == "2026-05-01 cs.AI 2605.00001: Old & New（其他 tag：LLM Agents）"
    assert synth["example_3"] == "2026-07-01 cs.AR 2607.00001: D（其他 tag：Pruning）"
    assert rows[1]["example_2"] == "" and rows[1]["example_1"].endswith("（其他 tag：Image Synthesis）")
    assert rows[2]["prior"] == "2026-11-27 合并复核：revert，不并入 Pruning"
    assert all(r["agent_decision"] == "" and r["agent_reason"] == "" for r in rows)
    assert json.loads(state_path.read_text(encoding="utf-8"))["status"] == "exported"


def test_the_model_sees_more_papers_than_the_examples(site, monkeypatch):
    posts, tags, todos = site
    for day in range(1, 7):
        _post(posts, f"2026-08-0{day}-cs.AI.md", [(f"2608.0000{day}", f"Paper {day}", "Image Synthesis")])
    monkeypatch.setattr(tag_review, "MODEL_PAPERS", 4)
    state_path, agent_path = _export(site, size=1)

    row = json.loads(state_path.read_text(encoding="utf-8"))["rows"][0]
    assert row["uses"] == "10" and len(row["papers"]) == 4
    # Spread over all its uses, first and last included.
    assert row["papers"][0].startswith("2026-05-01 cs.AI 2605.00001") and row["papers"][-1].startswith("2026-08-06")
    assert "papers" not in _rows(agent_path)[0]
    prompt = tag_review._model_messages([row], ["LLM Agent"], "rules", "examples")[1]["content"]
    assert "papers using it (4 spread over all dates):" in prompt
    assert all(f"- {p}" in prompt for p in row["papers"])


def test_spread_keeps_the_ends():
    assert tag_review._spread(3, 40) == [0, 1, 2]
    assert tag_review._spread(10, 4) == [0, 3, 6, 9]


def test_export_skips_names_in_open_batches_and_decided_names(site):
    _, tags, _ = site
    _export(site, size=1)
    tags.with_name(tag_review.DECISIONS_NAME).write_text(
        json.dumps({"decisions": {"LLM Pruning": {"decision": "map:Pruning"}}}), encoding="utf-8",
    )

    _, agent_path = _export(site, batch=2)

    assert [r["tag"] for r in _rows(agent_path)] == ["Computer Vision"]
    with pytest.raises(tag_review.ReviewError, match="already exists"):
        _export(site, batch=2)


LIST = ["Image Generation", "LLM Agent", "Tool Learning", "Data Attribution", "Feature Attribution"]


@pytest.mark.parametrize("raw,normalized", [
    (" Map: image generations ", "map:Image Generation"),
    ("ALIAS:LLM Agents", "alias:LLM Agent"),
    ("Drop", "drop"),
    # AND: list spelling, no repeats, sorted, so the order of targets does not matter.
    ("map:tool learning+LLM Agents", "map:LLM Agent + Tool Learning"),
    ("map: Tool Learning + LLM Agent + tool learning", "map:LLM Agent + Tool Learning"),
    ("map:LLM Agent + LLM Agents", "map:LLM Agent"),
    # OR, also with the pipes escaped as in the guide's Markdown table.
    ("split:Feature Attribution | data attribution", "split:Data Attribution | Feature Attribution"),
    ("Split:Feature Attribution \\| Data Attribution", "split:Data Attribution | Feature Attribution"),
])
def test_decisions_are_normalized(raw, normalized):
    assert tag_review.parse_decision(raw, arxiv_daily.build_tag_index(LIST)) == normalized


@pytest.mark.parametrize("raw,error", [
    ("map:Image Synthesis", "'Image Synthesis' is not in data/tags.json"),
    ("map:LLM Agent + Nope", "'Nope' is not in data/tags.json"),
    ("merge:LLM Agent", "is not map:, alias:, split:"),
    ("alias:LLM Agent + Tool Learning", "alias takes one target"),
    ("split:Data Attribution", "split needs two or more"),
    ("split:Data Attribution | data attribution", "split needs two or more"),
    ("split:Data Attribution + Feature Attribution", "split candidates are separated by \\|"),
    ("map:Data Attribution | Feature Attribution", "use split:"),
    ("map:LLM Agent + Tool Learning | Data Attribution", "mixes"),
    ("map:LLM Agent + ", "empty target"),
])
def test_invalid_decisions_are_rejected(raw, error):
    with pytest.raises(ValueError, match=error):
        tag_review.parse_decision(raw, arxiv_daily.build_tag_index(LIST))


def test_listed_tags_may_not_contain_a_separator(tmp_path):
    tags = tmp_path / "tags.json"
    tags.write_text(json.dumps({"tags": ["C++ Programming"]}), encoding="utf-8")
    with pytest.raises(tag_review.ReviewError, match="C\\+\\+ Programming"):
        tag_review._listed_index(tags)


def test_model_gets_the_guide_rules_but_not_the_reviewer_only_parts():
    rules = tag_review.guide_rules(tag_review.DEFAULT_GUIDE)
    assert rules.startswith("## 4. ")
    assert "## 5. " in rules and "map:<tag1> + <tag2>" in rules and "split:" in rules
    assert "## 6. " not in rules and "grep" not in rules


def test_model_runs_only_after_the_reviewer_agent(site, monkeypatch):
    _, tags, todos = site
    _, agent_path = _export(site)
    monkeypatch.setenv("ARXIV_UPDATE_KEY", "k")
    monkeypatch.setenv("ARXIV_UPDATE_API", "http://unused")
    monkeypatch.setenv("ARXIV_UPDATE_MODEL", "m")
    monkeypatch.setattr(arxiv_daily, "call_llm", lambda *a, **k: pytest.fail("model must wait"))

    with pytest.raises(tag_review.ReviewError, match="has not filled 3 row"):
        tag_review.propose(1, tags, todos, todos, engine="pipeline")


def _propose(site, monkeypatch, model_decisions):
    _, tags, todos = site
    monkeypatch.setenv("ARXIV_UPDATE_KEY", "k")
    monkeypatch.setenv("ARXIV_UPDATE_API", "http://unused")
    monkeypatch.setenv("ARXIV_UPDATE_MODEL", "test-model")
    prompts = []

    def fake_call_llm(messages, api, key, model, logger, batch_num=0, debug_dir=None, batch_label=None,
                      expected_ids=None, validate=None):
        prompts.append(messages[-1]["content"])
        raw = {"decisions": [{"tag": t.lower(), "decision": d, "reason": "r"} for t, d in model_decisions.items()]}
        return validate(raw), {}

    monkeypatch.setattr(arxiv_daily, "call_llm", fake_call_llm)
    tag_review.propose(1, tags, todos, todos, engine="pipeline")
    return prompts


def test_rounds_agree_whatever_the_order_of_targets(site, monkeypatch):
    posts, tags, todos = site
    tags.write_text(json.dumps({"tags": ["LLM Agent", "Image Generation", "Pruning", "Generative Model"]}),
                    encoding="utf-8")
    _, agent_path = _export(site)
    _fill_agent(agent_path, {"Image Synthesis": "split:Image Generation | Generative Model",
                             "Computer Vision": "drop", "LLM Pruning": "map:Pruning + LLM Agent"})
    _propose(site, monkeypatch, {"Image Synthesis": "split:generative model|image generation",
                                 "Computer Vision": "drop", "LLM Pruning": "map:LLM Agent+pruning"})

    review_path, counts = tag_review.merge(1, tags, todos)

    assert counts == {"agree": 3}
    suggestions = {r["tag"]: r["suggestion"] for r in _rows(review_path)}
    assert suggestions["Image Synthesis"] == "split:Generative Model | Image Generation"
    assert suggestions["LLM Pruning"] == "map:LLM Agent + Pruning"


def test_merge_puts_conflicts_first(site, monkeypatch):
    _, tags, todos = site
    state_path, agent_path = _export(site)
    _fill_agent(agent_path, {"Image Synthesis": "map:Image Generation", "Computer Vision": "drop",
                             "LLM Pruning": "keep"})
    prompts = _propose(site, monkeypatch, {"Image Synthesis": "map:image generation", "Computer Vision": "drop",
                                           "LLM Pruning": "map:Pruning"})

    review_path, counts = tag_review.merge(1, tags, todos)

    assert "Tag list: LLM Agent, Image Generation, Pruning" in prompts[0]
    assert tag_review.guide_rules(tag_review.DEFAULT_GUIDE) in prompts[0]
    assert "- LLM Pruning (merged into Pruning): revert" in prompts[0]
    assert "site owner's earlier decision: 2026-11-28 剪枝时从列表删除" in prompts[0]
    assert counts == {"agree": 2, "conflict": 1}
    rows = _rows(review_path)
    assert list(rows[0]) == tag_review.REVIEW_COLUMNS
    assert [(r["tag"], r["status"], r["suggestion"]) for r in rows] == [
        ("LLM Pruning", "conflict", ""),
        ("Image Synthesis", "agree", "map:Image Generation"),
        ("Computer Vision", "agree", "drop"),
    ]
    assert rows[0]["model_decision"] == "map:Pruning" and rows[0]["agent_decision"] == "keep"
    assert json.loads(state_path.read_text(encoding="utf-8"))["status"] == "merged"


def test_merge_sends_invalid_reviews_back(site, monkeypatch):
    _, tags, todos = site
    _, agent_path = _export(site)
    _fill_agent(agent_path, {"Image Synthesis": "map:Image Synthesis", "Computer Vision": "drop",
                             "LLM Pruning": "keep"})
    _propose(site, monkeypatch, {"Image Synthesis": "add", "Computer Vision": "drop", "LLM Pruning": "keep"})

    with pytest.raises(tag_review.ReviewError, match="Image Synthesis: 'Image Synthesis' is not in data/tags.json"):
        tag_review.merge(1, tags, todos)


def test_reviewer_may_only_change_its_own_columns(site, monkeypatch):
    _, tags, todos = site
    _, agent_path = _export(site)
    _fill_agent(agent_path, {"Image Synthesis": "drop", "Computer Vision": "drop", "LLM Pruning": "keep"})
    agent_path.write_text(agent_path.read_text(encoding="utf-8").replace("Image Synthesis\t4\t", "Image Synthesis\t5\t"), encoding="utf-8")

    with pytest.raises(tag_review.ReviewError, match="'Image Synthesis' has changed input columns: uses"):
        _propose(site, monkeypatch, {})


def test_model_answers_are_checked(site):
    _, tags, _ = site
    rows = [{"tag": "Image Synthesis"}, {"tag": "LLM Pruning"}]
    check = tag_review._decision_validator(rows, tag_review._listed_index(tags))

    # A malformed answer is asked for again as a whole.
    with pytest.raises(ValueError, match="no decision for \\['LLM Pruning'\\]"):
        check({"decisions": [{"tag": "Image Synthesis", "decision": "drop", "reason": "r"}]})
    with pytest.raises(ValueError, match="unknown tag"):
        check({"decisions": [{"tag": "Other", "decision": "drop"}]})
    # An invalid decision is kept with its error, to ask for that name again.
    assert check({"decisions": [{"tag": "Image Synthesis", "decision": "map:Nope"},
                                {"tag": "LLM Pruning", "decision": "keep", "reason": "r"}]}) == {
        "Image Synthesis": {"decision": "map:Nope", "reason": "", "invalid": "'Nope' is not in data/tags.json"},
        "LLM Pruning": {"decision": "keep", "reason": "r"},
    }


def _scripted_model(monkeypatch, answers):
    """answers(names, content of the last message) -> {name: decision}; returns the calls."""
    monkeypatch.setenv("ARXIV_UPDATE_KEY", "k")
    monkeypatch.setenv("ARXIV_UPDATE_API", "http://unused")
    monkeypatch.setenv("ARXIV_UPDATE_MODEL", "test-model")
    calls = []

    def fake_call_llm(messages, api, key, model, logger, batch_num=0, debug_dir=None, batch_label=None,
                      expected_ids=None, validate=None):
        calls.append((batch_label, messages[-1]["content"]))
        decided = answers(len(calls), messages[-1]["content"])
        return validate({"decisions": [{"tag": t, "decision": d, "reason": "r"} for t, d in decided.items()]}), {}

    monkeypatch.setattr(arxiv_daily, "call_llm", fake_call_llm)
    return calls


ALL_VALID = {"Image Synthesis": "map:Image Generation", "Computer Vision": "drop", "LLM Pruning": "keep"}


def test_invalid_decisions_are_asked_again(site, monkeypatch):
    _, tags, todos = site
    state_path, agent_path = _export(site)
    _fill_agent(agent_path, ALL_VALID)

    def answers(call, content):
        if call == 1:
            return {**ALL_VALID, "Image Synthesis": "split:Image Synthesis Pro | Image Generation"}
        assert "Image Synthesis: you answered 'split:Image Synthesis Pro | Image Generation'" in content
        return {"Image Synthesis": "map:Image Generation"}

    calls = _scripted_model(monkeypatch, answers)
    tag_review.propose(1, tags, todos, todos, engine="pipeline")

    assert [c[0] for c in calls] == ["tag_review_01_row001", "tag_review_01_row001_repair1"]
    decisions = json.loads(state_path.read_text(encoding="utf-8"))["model"]["decisions"]
    assert decisions["Image Synthesis"] == {"decision": "map:Image Generation", "reason": "r"}


def test_a_repeated_whole_answer_only_fixes_the_invalid_names(site, monkeypatch):
    _, tags, todos = site
    state_path, agent_path = _export(site)
    _fill_agent(agent_path, ALL_VALID)
    first = {**ALL_VALID, "Image Synthesis": "map:Nope"}
    # Asked again about one name, the model answers for all of them, changing another.
    calls = _scripted_model(monkeypatch, lambda call, content: (
        first if call == 1 else {**ALL_VALID, "LLM Pruning": "drop"}
    ))

    tag_review.propose(1, tags, todos, todos, engine="pipeline")

    assert len(calls) == 2
    decisions = json.loads(state_path.read_text(encoding="utf-8"))["model"]["decisions"]
    assert {t: d["decision"] for t, d in decisions.items()} == ALL_VALID


def test_a_crash_while_asking_again_keeps_the_first_answer(site, monkeypatch):
    _, tags, todos = site
    state_path, agent_path = _export(site)
    _fill_agent(agent_path, ALL_VALID)

    def crash_on_repair(call, content):
        if call == 2:
            raise ValueError("model down")
        return {**ALL_VALID, "Image Synthesis": "map:Nope"}

    _scripted_model(monkeypatch, crash_on_repair)
    with pytest.raises(tag_review.ReviewError, match="3 answers are saved"):
        tag_review.propose(1, tags, todos, todos, engine="pipeline")

    calls = _scripted_model(monkeypatch, lambda call, content: {"Image Synthesis": "map:Image Generation"})
    tag_review.propose(1, tags, todos, todos, engine="pipeline")

    # The rerun asks only for the name that was still invalid.
    assert [c[0] for c in calls] == ["tag_review_01_row001"]
    assert "] Image Synthesis" in calls[0][1] and "] Computer Vision" not in calls[0][1]
    decisions = json.loads(state_path.read_text(encoding="utf-8"))["model"]["decisions"]
    assert {t: d["decision"] for t, d in decisions.items()} == ALL_VALID


def test_decisions_still_invalid_go_to_the_review_table(site, monkeypatch):
    _, tags, todos = site
    _, agent_path = _export(site)
    _fill_agent(agent_path, ALL_VALID)
    calls = _scripted_model(monkeypatch, lambda call, content: (
        {**ALL_VALID, "Computer Vision": "map:Vision"} if call == 1 else {"Computer Vision": "map:Vision"}
    ))

    tag_review.propose(1, tags, todos, todos, engine="pipeline")
    review_path, counts = tag_review.merge(1, tags, todos)

    assert len(calls) == 1 + tag_review.REPAIR_ROUNDS
    assert counts == {"conflict": 1, "agree": 2}
    row = _rows(review_path)[0]
    assert (row["tag"], row["status"], row["model_decision"]) == ("Computer Vision", "conflict", "(invalid) map:Vision")
    assert row["model_reason"] == "r（无效：'Vision' is not in data/tags.json）"


def test_a_failed_run_keeps_its_decisions_and_resumes(site, monkeypatch):
    _, tags, todos = site
    state_path, agent_path = _export(site)
    _fill_agent(agent_path, ALL_VALID)
    monkeypatch.setattr(tag_review, "PROPOSE_CHUNK", 2)

    def first_run(call, content):
        if call == 2:
            raise ValueError("model down")
        return {t: ALL_VALID[t] for t in ALL_VALID if f"] {t}" in content}

    _scripted_model(monkeypatch, first_run)
    with pytest.raises(tag_review.ReviewError, match="2 answers are saved, run it again"):
        tag_review.propose(1, tags, todos, todos, engine="pipeline")
    assert json.loads(state_path.read_text(encoding="utf-8"))["status"] == "exported"

    calls = _scripted_model(monkeypatch, lambda call, content: {"LLM Pruning": "keep"})
    tag_review.propose(1, tags, todos, todos, engine="pipeline")

    assert [c[0] for c in calls] == ["tag_review_01_row003"]
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["status"] == "proposed" and set(state["model"]["decisions"]) == set(ALL_VALID)


# ---------------------------------------------------------------------------
# apply
# ---------------------------------------------------------------------------

def _real_post(posts, name, papers):
    """A post with a header overview and one section, as the pipeline writes them."""
    header = (
        "---\ntitle: t\n---\n\ncs.AI 领域共有论文更新：\n\n- **1 篇新投稿**：x\n\n**整体趋势**：x\n\n---\n\n"
        f"## 新投稿 ({len(papers)})\n\n"
    )
    body = "".join(
        f'<h3 id="{i}">[{i}] {title}</h3>\n- **arXiv**: [{pid}](https://arxiv.org/abs/{pid})\n'
        f"- **Tags**: {tags}\n- **Summary**: s\n\n"
        for i, (pid, title, tags) in enumerate(papers, start=1)
    )
    (posts / name).write_text(arxiv_daily.rebuild_tag_overview(header + body), encoding="utf-8")


DECIDED = {
    "Image Synthesis": "ok",                              # suggestion alias:Image Generation
    "Computer Vision": "drop",
    "Tool-Augmented Agent": "map:Tool Learning + LLM Agent",
    "New Topic": "add",
    "Old Topic": "map:New Topic",                         # a name this batch adds
    "Attribution": "split:Data Attribution | Feature Attribution",
    "Undecided": "",
}


@pytest.fixture
def reviewed(tmp_path):
    posts, todos = tmp_path / "_posts", tmp_path / "todos"
    posts.mkdir()
    todos.mkdir()
    tags = tmp_path / "tags.json"
    tags.write_text(json.dumps({"tags": ["LLM Agent", "Image Generation", "Tool Learning", "Data Attribution",
                                         "Feature Attribution"], "probation": {"Tool Learning": "2026-11-20"}}),
                    encoding="utf-8")
    (tmp_path / "tag_mapping.json").write_text(json.dumps({
        "notes": "n", "mapping": {"BIM": "Building Information Modeling"},
    }), encoding="utf-8")
    tags.with_name(tag_review.DECISIONS_NAME).write_text(json.dumps({"decisions": {
        "BIM": {"decision": "alias:Building Information Modeling", "batch": "mapping"},
    }}), encoding="utf-8")
    _real_post(posts, "2026-05-01-cs.AI.md", [
        ("2605.00001", "A", "LLM Agent, Image Synthesis"),
        ("2605.00002", "B", "Image Synthesis, Computer Vision"),
        ("2605.00003", "C", "Tool-Augmented Agent, LLM Agent"),
        ("2605.00004", "D", "Computer Vision, Attribution"),
    ])
    _post(posts, "2026-06-01-cs.AI.md", [("2606.00001", "E", "Old Topic, Undecided")])
    state = {"batch": 1, "status": "merged", "rows": [{"tag": t} for t in DECIDED]}
    (todos / "2026-11-29-offlist-tag-review-01.json").write_text(json.dumps(state), encoding="utf-8")
    # paper_count only matters to split, which needs two papers.
    rows = [{"tag": t, "paper_count": "2", "decision": d,
             "suggestion": "alias:Image Generation" if t == "Image Synthesis" else "",
             "notes": "n" if t == "New Topic" else ""} for t, d in DECIDED.items()]
    tag_review._write_tsv(todos / "2026-11-29-offlist-tag-review-01.tsv", tag_review.REVIEW_COLUMNS, rows)
    return posts, tags, todos


def _apply(reviewed, **kw):
    posts, tags, todos = reviewed
    return tag_review.apply(1, posts, tags, todos, "2026-12-01", **kw)


def _tag_lines(path):
    return [line for line in path.read_text(encoding="utf-8").splitlines() if line.startswith("- **Tags**")]


def test_apply_adds_tags_then_rewrites_the_posts(reviewed):
    posts, tags, todos = reviewed
    before = (posts / "2026-05-01-cs.AI.md").read_text(encoding="utf-8")

    result = _apply(reviewed)

    saved = json.loads(tags.read_text(encoding="utf-8"))
    # Added without probation; Old Topic maps onto the newly added tag.
    assert saved["tags"][-1] == "New Topic" and saved["probation"] == {"Tool Learning": "2026-11-20"}
    assert _tag_lines(posts / "2026-05-01-cs.AI.md") == [
        "- **Tags**: LLM Agent, Image Generation",
        "- **Tags**: Image Generation",
        "- **Tags**: Tool Learning, LLM Agent",          # AND, deduplicated against LLM Agent
        "- **Tags**: Computer Vision, Attribution",      # no listed tag would be left; split comes later
    ]
    assert _tag_lines(posts / "2026-06-01-cs.AI.md") == ["- **Tags**: New Topic, Undecided"]
    after = (posts / "2026-05-01-cs.AI.md").read_text(encoding="utf-8")
    assert after != before and "Image Generation" in after.split("## 新投稿")[0]
    assert result.fallback == [{"post": "2026-05-01-cs.AI.md", "paper": "2605.00004", "tag": "Computer Vision"}]
    assert (result.split, result.pending) == (["Attribution"], ["Undecided"])


def test_apply_records_decisions_rewrites_and_aliases(reviewed):
    posts, tags, todos = reviewed
    _apply(reviewed)

    log = [json.loads(line) for line in tags.with_name("tag_log.jsonl").read_text(encoding="utf-8").splitlines()]
    assert {(e["paper"], e["from"], e["decision"]) for e in log} == {
        ("2605.00001", "Image Synthesis", "alias"), ("2605.00002", "Image Synthesis", "alias"),
        ("2605.00002", "Computer Vision", "drop"), ("2605.00003", "Tool-Augmented Agent", "map"),
        ("2606.00001", "Old Topic", "map"),
    }
    and_event = next(e for e in log if e["from"] == "Tool-Augmented Agent")
    assert and_event == {
        "event": "rewrite", "date": "2026-12-01", "batch": 1, "post": "2026-05-01-cs.AI.md", "paper": "2605.00003",
        "from": "Tool-Augmented Agent", "decision": "map", "to": ["LLM Agent", "Tool Learning"],
        "before": ["Tool-Augmented Agent", "LLM Agent"], "after": ["Tool Learning", "LLM Agent"],
    }
    # Renames come before drops, and each step chains on the previous one.
    steps = [e for e in log if e["paper"] == "2605.00002"]
    assert steps[0]["after"] == steps[1]["before"] == ["Image Generation", "Computer Vision"]

    mapping = json.loads(tags.with_name("tag_mapping.json").read_text(encoding="utf-8"))
    # Generated from all alias decisions, the earlier one included.
    assert mapping == {"notes": tag_review.MAPPING_NOTES, "mapping": {
        "BIM": "Building Information Modeling", "Image Synthesis": "Image Generation"}}
    decided = json.loads(tags.with_name(tag_review.DECISIONS_NAME).read_text(encoding="utf-8"))
    assert decided["decisions"]["New Topic"] == {
        "decision": "add", "batch": 1, "date": "2026-12-01", "source": "2026-11-29-offlist-tag-review-01.tsv",
        "notes": "n",
    }
    assert decided["decisions"]["Attribution"]["status"] == "split pending"
    assert "Undecided" not in decided["decisions"]
    review = decided["reviews"][0]
    assert review["rewrites"] == 5 and review["drop_blocked"][0]["paper"] == "2605.00004"
    state = json.loads((todos / "2026-11-29-offlist-tag-review-01.json").read_text(encoding="utf-8"))
    assert state["status"] == "applied"
    with pytest.raises(tag_review.ReviewError, match="'applied', expected 'merged'"):
        _apply(reviewed)


def test_dry_run_writes_nothing(reviewed, tmp_path):
    files = {p: p.read_text(encoding="utf-8") for p in tmp_path.rglob("*") if p.is_file()}

    result = _apply(reviewed, dry_run=True)

    assert len(result.events) == 5 and result.added == ["New Topic"]
    assert {p: p.read_text(encoding="utf-8") for p in tmp_path.rglob("*") if p.is_file()} == files


def _redecide(reviewed, tag, decision, suggestion=""):
    _, _, todos = reviewed
    path = todos / "2026-11-29-offlist-tag-review-01.tsv"
    rows = tag_review._read_tsv(path)
    for row in rows:
        if row["tag"] == tag:
            row["decision"], row["suggestion"] = decision, suggestion
    tag_review._write_tsv(path, tag_review.REVIEW_COLUMNS, rows)


def test_a_target_in_the_batch_must_be_added(reviewed):
    _redecide(reviewed, "New Topic", "keep")
    with pytest.raises(tag_review.ReviewError, match="Old Topic: 'New Topic' is not in data/tags.json "
                                                     "\\(a name of this batch can be a target only if"):
        _apply(reviewed, dry_run=True)


def test_ok_needs_a_suggestion(reviewed):
    _redecide(reviewed, "Computer Vision", "ok")
    with pytest.raises(tag_review.ReviewError, match="Computer Vision: ok, but the two rounds disagree"):
        _apply(reviewed, dry_run=True)


def test_only_tags_and_overview_lines_may_change():
    tag_review._check_changed_lines("p", "- **Tags**: A\n**整体趋势**：x", "- **Tags**: B\n**整体趋势**：y")
    with pytest.raises(tag_review.ReviewError, match="must not touch"):
        tag_review._check_changed_lines("p", "- **Summary**: a", "- **Summary**: b")
    with pytest.raises(tag_review.ReviewError, match="number of lines"):
        tag_review._check_changed_lines("p", "a", "a\nb")


# ---------------------------------------------------------------------------
# step 7: split names, paper by paper
# ---------------------------------------------------------------------------

@pytest.fixture
def splitting(reviewed):
    posts, tags, todos = reviewed
    _apply(reviewed)
    # The same paper again in a later post, and another paper with the split name.
    _post(posts, "2026-06-02-cs.AI.md", [
        ("2605.00004", "D &amp; more", "Attribution, Data Attribution"),
        ("2606.00002", "F", "attribution"),
    ])
    return posts, tags, todos


def _split_export(splitting):
    posts, tags, todos = splitting
    return tag_review.split_export(1, posts, tags, todos, "2026-12-02")


def test_split_export_has_one_row_per_paper(splitting):
    state_path, agent_path = _split_export(splitting)

    rows = _rows(agent_path)
    assert list(rows[0]) == tag_review.SPLIT_AGENT_COLUMNS
    assert [(r["paper"], r["posts"]) for r in rows] == [
        ("2605.00004", "2026-05-01-cs.AI.md, 2026-06-02-cs.AI.md"),
        ("2606.00002", "2026-06-02-cs.AI.md"),
    ]
    first = rows[0]
    assert first["candidates"] == "Data Attribution | Feature Attribution"
    # Title, tags and summary of the latest post.
    assert (first["title"], first["other_tags"], first["summary"]) == ("D & more", "Data Attribution", "s")
    assert rows[1]["other_tags"] == "无"
    assert json.loads(state_path.read_text(encoding="utf-8"))["kind"] == "split"
    with pytest.raises(tag_review.ReviewError, match="already exists"):
        _split_export(splitting)


def test_split_export_needs_an_applied_batch(reviewed):
    posts, tags, todos = reviewed
    with pytest.raises(tag_review.ReviewError, match="'merged', expected 'applied'"):
        tag_review.split_export(1, posts, tags, todos, "2026-12-02")


@pytest.mark.parametrize("raw,normalized", [
    ("feature attributions", "Feature Attribution"),
    ("Feature Attribution + data attribution", "Data Attribution + Feature Attribution"),
    ("DROP", "drop"),
])
def test_choices_are_normalized(raw, normalized):
    assert tag_review.parse_choice(raw, ["Data Attribution", "Feature Attribution"]) == normalized


@pytest.mark.parametrize("raw,error", [
    ("Credit Assignment", "'Credit Assignment' is not a candidate \\(Data Attribution \\| Feature Attribution\\)"),
    ("Data Attribution | Feature Attribution", "joined by \\+"),
    ("Data Attribution + ", "empty choice"),
])
def test_invalid_choices_are_rejected(raw, error):
    with pytest.raises(ValueError, match=error):
        tag_review.parse_choice(raw, ["Data Attribution", "Feature Attribution"])


def _fill_split(agent_path, choices):
    lines = agent_path.read_text(encoding="utf-8").splitlines()
    out = [lines[0]]
    for line in lines[1:]:
        cells = line.split("\t")
        cells[-2], cells[-1] = choices[cells[2]], "理由"
        out.append("\t".join(cells))
    agent_path.write_text("\n".join(out) + "\n", encoding="utf-8")


def _split_model(monkeypatch, answers):
    """answers(call number, prompt) -> {row number: choice}."""
    monkeypatch.setenv("ARXIV_UPDATE_KEY", "k")
    monkeypatch.setenv("ARXIV_UPDATE_API", "http://unused")
    monkeypatch.setenv("ARXIV_UPDATE_MODEL", "test-model")
    calls = []

    def fake_call_llm(messages, api, key, model, logger, batch_num=0, debug_dir=None, batch_label=None,
                      expected_ids=None, validate=None):
        calls.append((batch_label, messages[-1]["content"]))
        chosen = answers(len(calls), messages[-1]["content"])
        return validate({"choices": [{"row": r, "choice": c, "reason": "r"} for r, c in chosen.items()]}), {}

    monkeypatch.setattr(arxiv_daily, "call_llm", fake_call_llm)
    return calls


def test_split_rounds_are_compared(splitting, monkeypatch):
    _, _, todos = splitting
    _, agent_path = _split_export(splitting)
    with pytest.raises(tag_review.ReviewError, match="has not filled 2 row"):
        tag_review.split_propose(1, todos, todos, engine="pipeline")
    _fill_split(agent_path, {"2605.00004": "feature attribution", "2606.00002": "drop"})
    calls = _split_model(monkeypatch, lambda call, prompt: (
        {1: "Feature Attribution", 2: "Credit Assignment"} if call == 1 else {2: "Data Attribution"}
    ))

    tag_review.split_propose(1, todos, todos, engine="pipeline")
    review_path, counts = tag_review.split_merge(1, todos)

    prompt = calls[0][1]
    assert tag_review.guide_split_rules(tag_review.DEFAULT_GUIDE) in prompt
    assert "candidates: Data Attribution | Feature Attribution" in prompt and "summary: s" in prompt
    assert "paper 2606.00002 (Attribution): you answered 'Credit Assignment'" in calls[1][1]
    assert counts == {"agree": 1, "conflict": 1}
    rows = _rows(review_path)
    assert list(rows[0]) == tag_review.SPLIT_REVIEW_COLUMNS
    assert [(r["paper"], r["status"], r["model_choice"], r["agent_choice"], r["suggestion"]) for r in rows] == [
        ("2606.00002", "conflict", "Data Attribution", "drop", ""),
        ("2605.00004", "agree", "Feature Attribution", "Feature Attribution", "Feature Attribution"),
    ]


def test_split_merge_sends_invalid_choices_back(splitting, monkeypatch):
    _, _, todos = splitting
    _, agent_path = _split_export(splitting)
    _fill_split(agent_path, {"2605.00004": "Credit Assignment", "2606.00002": "drop"})
    _split_model(monkeypatch, lambda call, prompt: {1: "drop", 2: "drop"})
    tag_review.split_propose(1, todos, todos, engine="pipeline")

    with pytest.raises(tag_review.ReviewError, match="2605.00004 \\(Attribution\\): 'Credit Assignment' is not a candidate"):
        tag_review.split_merge(1, todos)


def test_the_model_gets_the_per_paper_rules_only():
    rules = tag_review.guide_split_rules(tag_review.DEFAULT_GUIDE)
    assert rules.startswith("## 8. ") and "drop" in rules and "## 9. " not in rules


def _split_decide(todos, decisions):
    """decisions: {paper: decision} written into the split review table."""
    path = next(todos.glob("*-01-split.tsv"))
    rows = tag_review._read_tsv(path)
    for row in rows:
        row["decision"] = decisions.get(row["paper"], "")
    tag_review._write_tsv(path, tag_review.SPLIT_REVIEW_COLUMNS, rows)


@pytest.fixture
def split_reviewed(splitting, monkeypatch):
    posts, tags, todos = splitting
    _, agent_path = _split_export(splitting)
    # A third paper whose only other tag is not listed, so dropping the name is not done.
    _fill_split(agent_path, {"2605.00004": "Feature Attribution", "2606.00002": "drop"})
    _split_model(monkeypatch, lambda call, prompt: {1: "Feature Attribution", 2: "Data Attribution"})
    tag_review.split_propose(1, todos, todos, engine="pipeline")
    tag_review.split_merge(1, todos)
    return posts, tags, todos


def test_split_apply_rewrites_each_paper_in_all_its_posts(split_reviewed):
    posts, tags, todos = split_reviewed
    _split_decide(todos, {"2605.00004": "ok", "2606.00002": "Data Attribution + Feature Attribution"})

    result = tag_review.split_apply(1, posts, tags, todos, "2026-12-03")

    # 2605.00004 is in two posts; Data Attribution is already on it in the later one.
    assert _tag_lines(posts / "2026-05-01-cs.AI.md")[3] == "- **Tags**: Computer Vision, Feature Attribution"
    assert _tag_lines(posts / "2026-06-02-cs.AI.md") == [
        "- **Tags**: Feature Attribution, Data Attribution",
        "- **Tags**: Data Attribution, Feature Attribution",
    ]
    assert len(result.events) == 3 and {e["decision"] for e in result.events} == {"split"}
    later = next(e for e in result.events if e["post"] == "2026-06-02-cs.AI.md" and e["paper"] == "2605.00004")
    assert (later["to"], later["before"], later["after"]) == (
        ["Feature Attribution"], ["Attribution", "Data Attribution"], ["Feature Attribution", "Data Attribution"],
    )
    decided = json.loads(tags.with_name(tag_review.DECISIONS_NAME).read_text(encoding="utf-8"))
    entry = decided["decisions"]["Attribution"]
    assert entry["status"] == "split done" and entry["split_source"].endswith("-01-split.tsv")
    assert decided["reviews"][-1]["kind"] == "split"
    log = tags.with_name("tag_log.jsonl").read_text(encoding="utf-8").splitlines()
    assert sum('"decision": "split"' in line for line in log) == 3


def test_split_papers_left_blank_stay_pending(split_reviewed):
    posts, tags, todos = split_reviewed
    _split_decide(todos, {"2605.00004": "drop"})

    result = tag_review.split_apply(1, posts, tags, todos, "2026-12-03")

    assert result.pending == ["2606.00002|Attribution"]
    assert _tag_lines(posts / "2026-06-02-cs.AI.md")[1] == "- **Tags**: attribution"
    # In the first post the paper's other tag is not listed, so the drop waits for re-tagging.
    assert result.fallback == [{"post": "2026-05-01-cs.AI.md", "paper": "2605.00004", "tag": "Attribution"}]
    assert _tag_lines(posts / "2026-06-02-cs.AI.md")[0] == "- **Tags**: Data Attribution"
    entry = json.loads(tags.with_name(tag_review.DECISIONS_NAME).read_text(encoding="utf-8"))["decisions"]["Attribution"]
    assert entry["status"] == "split pending" and entry["pending_papers"] == ["2606.00002"]


def test_split_choices_follow_the_current_candidates(split_reviewed):
    posts, tags, todos = split_reviewed
    _split_decide(todos, {"2605.00004": "Image Generation", "2606.00002": "drop"})
    with pytest.raises(tag_review.ReviewError, match="'Image Generation' is not a candidate"):
        tag_review.split_apply(1, posts, tags, todos, "2026-12-03", dry_run=True)

    # A candidate added to the name's decision is accepted.
    path = tags.with_name(tag_review.DECISIONS_NAME)
    decided = json.loads(path.read_text(encoding="utf-8"))
    decided["decisions"]["Attribution"]["decision"] += " | Image Generation"
    path.write_text(json.dumps(decided), encoding="utf-8")
    result = tag_review.split_apply(1, posts, tags, todos, "2026-12-03", dry_run=True)
    assert result.counts == {"one": 1, "drop": 1}


def test_papers_decided_later_are_applied_on_their_own(split_reviewed):
    posts, tags, todos = split_reviewed
    _split_decide(todos, {"2605.00004": "Feature Attribution"})
    tag_review.split_apply(1, posts, tags, todos, "2026-12-03")
    with pytest.raises(tag_review.ReviewError, match="'applied', expected 'merged'"):
        tag_review.split_apply(1, posts, tags, todos, "2026-12-03")
    before = _tag_lines(posts / "2026-05-01-cs.AI.md")

    # The name gets a candidate, and the blank paper a decision that uses it.
    path = tags.with_name(tag_review.DECISIONS_NAME)
    decided = json.loads(path.read_text(encoding="utf-8"))
    decided["decisions"]["Attribution"]["decision"] += " | Image Generation"
    path.write_text(json.dumps(decided), encoding="utf-8")
    _split_decide(todos, {"2605.00004": "Feature Attribution", "2606.00002": "Image Generation"})
    result = tag_review.split_apply(1, posts, tags, todos, "2026-12-04", pending_only=True)

    assert [(e["paper"], e["to"]) for e in result.events] == [("2606.00002", ["Image Generation"])]
    assert _tag_lines(posts / "2026-06-02-cs.AI.md")[1] == "- **Tags**: Image Generation"
    assert _tag_lines(posts / "2026-05-01-cs.AI.md") == before
    entry = json.loads(path.read_text(encoding="utf-8"))["decisions"]["Attribution"]
    assert entry["status"] == "split done" and "pending_papers" not in entry
    state = json.loads(next(todos.glob("*-01-split.json")).read_text(encoding="utf-8"))
    assert state["status"] == "applied" and len(state["applied_later"]) == 1
    with pytest.raises(tag_review.ReviewError, match="no papers left pending"):
        tag_review.split_apply(1, posts, tags, todos, "2026-12-04", pending_only=True)


# ---------------------------------------------------------------------------
# drops left undone
# ---------------------------------------------------------------------------

BLOCKED_POST = "2026-05-01-cs.AI.md"


@pytest.fixture
def blocked(tmp_path):
    """Drops apply and split-apply left undone; since then, some papers got a listed tag."""
    posts = tmp_path / "_posts"
    posts.mkdir()
    tags = tmp_path / "tags.json"
    tags.write_text(json.dumps({"tags": ["LLM Agent", "Image Generation", "Data Attribution"]}), encoding="utf-8")
    _real_post(posts, BLOCKED_POST, [
        ("2605.00001", "A", "Computer Vision, Image Generation"),   # got a listed tag
        ("2605.00002", "B", "Computer Vision, Visual Illusion"),    # still has none
        ("2605.00003", "C", "Attribution, LLM Agent"),              # a per-paper drop, now doable
        ("2605.00004", "D", "LLM Agent"),                           # Deep Learning is gone
    ])

    def blocked_on(paper, tag):
        return {"post": BLOCKED_POST, "paper": paper, "tag": tag}

    tags.with_name(tag_review.DECISIONS_NAME).write_text(json.dumps({
        "decisions": {
            "Computer Vision": {"decision": "drop", "batch": 1},
            "Attribution": {"decision": "split:Data Attribution | Feature Attribution", "batch": 1},
            "Deep Learning": {"decision": "drop", "batch": 2},
        },
        "reviews": [
            {"batch": 1, "drop_blocked": [blocked_on("2605.00001", "Computer Vision"),
                                          blocked_on("2605.00002", "Computer Vision")]},
            {"batch": 1, "kind": "split", "drop_blocked": [blocked_on("2605.00003", "Attribution")]},
            {"batch": 2, "drop_blocked": [blocked_on("2605.00004", "Deep Learning")]},
        ],
    }), encoding="utf-8")
    return posts, tags


def test_a_dry_retry_of_undone_drops_writes_nothing(blocked):
    posts, tags = blocked
    before = (posts / BLOCKED_POST).read_text(encoding="utf-8")
    decided = tags.with_name(tag_review.DECISIONS_NAME).read_text(encoding="utf-8")

    result = tag_review.retry_drops(posts, tags, "2026-12-02", dry_run=True)

    assert [(d["paper"], d["tag"], d["batch"]) for d in result.done] == [
        ("2605.00001", "Computer Vision", 1), ("2605.00003", "Attribution", 1)]
    assert [d["paper"] for d in result.still] == ["2605.00002"]
    assert [d["paper"] for d in result.gone] == ["2605.00004"]
    assert (posts / BLOCKED_POST).read_text(encoding="utf-8") == before
    assert tags.with_name(tag_review.DECISIONS_NAME).read_text(encoding="utf-8") == decided
    assert not tags.with_name("tag_log.jsonl").exists()


def test_undone_drops_are_done_once_the_paper_keeps_a_listed_tag(blocked):
    posts, tags = blocked

    tag_review.retry_drops(posts, tags, "2026-12-02")

    assert _tag_lines(posts / BLOCKED_POST) == [
        "- **Tags**: Image Generation",
        "- **Tags**: Computer Vision, Visual Illusion",
        "- **Tags**: LLM Agent",
        "- **Tags**: LLM Agent",
    ]
    log = [json.loads(line) for line in tags.with_name("tag_log.jsonl").read_text(encoding="utf-8").splitlines()]
    # The rewrites keep the batch and kind of the review that left them undone.
    assert log == [
        {"event": "rewrite", "date": "2026-12-02", "batch": 1, "post": BLOCKED_POST, "paper": "2605.00001",
         "from": "Computer Vision", "decision": "drop", "to": [],
         "before": ["Computer Vision", "Image Generation"], "after": ["Image Generation"]},
        {"event": "rewrite", "date": "2026-12-02", "batch": 1, "post": BLOCKED_POST, "paper": "2605.00003",
         "from": "Attribution", "decision": "split", "to": [],
         "before": ["Attribution", "LLM Agent"], "after": ["LLM Agent"]},
    ]
    record = json.loads(tags.with_name(tag_review.DECISIONS_NAME).read_text(encoding="utf-8"))
    retry = record["reviews"][-1]
    assert retry["kind"] == "drop-retry" and (retry["rewrites"], retry["posts"]) == (2, 1)
    assert [d["paper"] for d in retry["done"]] == ["2605.00001", "2605.00003"]
    assert [d["paper"] for d in retry["gone"]] == ["2605.00004"]
    assert [d["paper"] for d in retry["still_blocked"]] == ["2605.00002"]
    # Only the drop still blocked is left for the next retry, which then writes nothing.
    assert [b["paper"] for b in tag_review.blocked_drops(record)] == ["2605.00002"]
    again = tag_review.retry_drops(posts, tags, "2026-12-03")
    assert (again.done, again.gone, [d["paper"] for d in again.still]) == ([], [], ["2605.00002"])
    assert len(json.loads(tags.with_name(tag_review.DECISIONS_NAME).read_text(encoding="utf-8"))["reviews"]) == 4


def test_an_undone_drop_whose_name_was_decided_again_is_refused(blocked):
    posts, tags = blocked
    path = tags.with_name(tag_review.DECISIONS_NAME)
    record = json.loads(path.read_text(encoding="utf-8"))
    record["decisions"]["Computer Vision"]["decision"] = "keep"
    path.write_text(json.dumps(record), encoding="utf-8")

    with pytest.raises(tag_review.ReviewError, match="2605.00001 \\(Computer Vision\\): now 'keep'"):
        tag_review.retry_drops(posts, tags, "2026-12-02", dry_run=True)


# ---------------------------------------------------------------------------
# step 8: papers without a listed tag get one added
# ---------------------------------------------------------------------------

def _page(pages, post, papers):
    """The saved listing page of a post; papers are (arXiv id, title, subjects, abstract, comments)."""
    date, field = post[:10], post[11:-3]
    items = "".join(
        f'<dt><a name="item{i}">[{i}]</a> <a>arXiv:{pid}</a></dt>\n<dd><div class="meta">\n'
        f'<div class="list-title mathjax"><span class="descriptor">Title:</span> {title}</div>\n'
        + (f'<div class="list-comments mathjax"><span class="descriptor">Comments:</span> {comments}</div>\n'
           if comments else "")
        + f'<div class="list-subjects"><span class="descriptor">Subjects:</span> {subjects}</div>\n'
        f'<p class="mathjax">{abstract}</p>\n</div></dd>\n'
        for i, (pid, title, subjects, abstract, comments) in enumerate(papers, start=1)
    )
    (pages / field).mkdir(parents=True, exist_ok=True)
    (pages / field / f"{date}.html").write_text(
        f"<p>Showing new listings for Friday, 1 May 2026</p>\n"
        f"<h3>New submissions (showing {len(papers)} of {len(papers)} entries)</h3>\n{items}", encoding="utf-8")


@pytest.fixture
def untagged(blocked, tmp_path):
    """Papers without a listed tag: kept names, an undone drop, an undecided name; one in two posts."""
    posts, tags = blocked
    todos, pages = tmp_path / "todos", tmp_path / "pages"
    todos.mkdir()
    _real_post(posts, "2026-06-01-cs.AI.md", [
        ("2606.00001", "Groups", "Group Theory"),                   # kept
        ("2605.00002", "B", "Visual Illusion"),                      # B again, its tags differ
        ("2606.00003", "Logic", "History of Computing"),            # undecided
        ("2606.00004", "Tagged", "LLM Agent, Group Theory"),         # has a listed tag
    ])
    _real_post(posts, "2026-06-02-cs.AR.md", [("2606.00005", "Power", "Power Measurement")])   # no saved page
    path = tags.with_name(tag_review.DECISIONS_NAME)
    record = json.loads(path.read_text(encoding="utf-8"))
    record["decisions"].update({name: {"decision": "keep"} for name in ("Group Theory", "Visual Illusion",
                                                                        "Power Measurement")})
    path.write_text(json.dumps(record), encoding="utf-8")
    _page(pages, "2026-06-01-cs.AI.md", [
        ("2606.00001", "Groups", '<span class="primary-subject">Group Theory (math.GR)</span>; '
                                 'Artificial Intelligence (cs.AI)', "We prove a group is abelian.", "9 pages"),
        ("2605.00002", "B", '<span class="primary-subject">Artificial Intelligence (cs.AI)</span>',
         "Visual illusions in vision models.", ""),
    ])
    return posts, tags, todos, pages


def _fallback_export(untagged, date="2026-12-02"):
    posts, tags, todos, pages = untagged
    return tag_review.fallback_export(posts, tags, todos, pages, date)


def test_fallback_export_lists_papers_without_a_listed_tag(untagged):
    state_path, agent_path = _fallback_export(untagged)

    rows = {r["paper"]: r for r in _rows(agent_path)}
    assert list(_rows(agent_path)[0]) == tag_review.FALLBACK_AGENT_COLUMNS
    # The other papers of the first post have a listed tag, as has 2606.00004.
    assert list(rows) == ["2605.00002", "2606.00001", "2606.00003", "2606.00005"]
    groups = rows["2606.00001"]
    assert (groups["subjects"], groups["abstract"], groups["comments"]) == (
        "math.GR; cs.AI", "We prove a group is abelian.", "9 pages")
    assert groups["tags"] == "Group Theory (keep)"
    assert rows["2606.00003"]["tags"] == "History of Computing (未决定)"
    # Several posts with different tags are listed post by post; the abstract comes from the latest page.
    b = rows["2605.00002"]
    assert b["posts"] == "2026-05-01-cs.AI.md, 2026-06-01-cs.AI.md"
    assert b["tags"] == ("2026-05-01-cs.AI.md: Computer Vision (drop 未执行), Visual Illusion (keep); "
                         "2026-06-01-cs.AI.md: Visual Illusion (keep)")
    assert b["abstract"] == "Visual illusions in vision models."
    # Without a saved page, the post's summary stands in.
    assert (rows["2606.00005"]["abstract"], rows["2606.00005"]["subjects"]) == ("（没有保存的列表页，post 里的摘要：s）", "")
    assert json.loads(state_path.read_text(encoding="utf-8"))["status"] == "exported"
    with pytest.raises(tag_review.ReviewError, match="is not applied yet"):
        _fallback_export(untagged, "2026-12-03")


@pytest.mark.parametrize("raw,normalized", [
    ("llm agent", "LLM Agent"),
    ("Image Generation + LLM Agent", "Image Generation + LLM Agent"),
    ("LLM Agent + image generation + LLM Agent", "Image Generation + LLM Agent"),
    ("NONE", "none"),
])
def test_fallback_choices_are_normalized(raw, normalized):
    index = arxiv_daily.build_tag_index(["LLM Agent", "Image Generation", "Data Attribution"])
    assert tag_review.parse_fallback_choice(raw, index) == normalized


@pytest.mark.parametrize("raw,error", [
    ("Group Theory", "'Group Theory' is not in data/tags.json"),
    ("LLM Agent + Image Generation + Data Attribution", "at most 2 tags"),
    ("LLM Agent | Image Generation", "join tags with \\+"),
])
def test_invalid_fallback_choices_are_rejected(raw, error):
    index = arxiv_daily.build_tag_index(["LLM Agent", "Image Generation", "Data Attribution"])
    with pytest.raises(ValueError, match=error):
        tag_review.parse_fallback_choice(raw, index)


def _fill_fallback(agent_path, choices):
    lines = agent_path.read_text(encoding="utf-8").splitlines()
    out = [lines[0]]
    for line in lines[1:]:
        cells = line.split("\t")
        cells[-2], cells[-1] = choices[cells[0]], "理由"
        out.append("\t".join(cells))
    agent_path.write_text("\n".join(out) + "\n", encoding="utf-8")


AGENT_FALLBACK = {"2605.00002": "image generation", "2606.00001": "none",
                  "2606.00003": "LLM Agent + Data Attribution", "2606.00005": "LLM Agent"}


def _reviewed_fallback(untagged, monkeypatch, final):
    """Both rounds and the site owner's decisions; final: {paper: decision}."""
    posts, tags, todos, pages = untagged
    _, agent_path = _fallback_export(untagged)
    _fill_fallback(agent_path, AGENT_FALLBACK)
    # Rows are in export order: 2605.00002, 2606.00001, 2606.00003, 2606.00005.
    calls = _split_model(monkeypatch, lambda call, prompt: (
        {1: "Image Generation", 2: "none", 3: "LLM Agent", 4: "Power Measurement"} if call == 1 else {4: "LLM Agent"}))
    tag_review.fallback_propose(todos, todos, engine="pipeline", posts_dir=posts, tags_path=tags)
    review_path, counts = tag_review.fallback_merge(tags, todos)
    rows = _rows(review_path)
    for row in rows:
        row["decision"] = final.get(row["paper"], "")
    tag_review._write_tsv(review_path, tag_review.FALLBACK_REVIEW_COLUMNS, rows)
    return calls, review_path, counts


def test_fallback_rounds_are_compared(untagged, monkeypatch):
    calls, review_path, counts = _reviewed_fallback(untagged, monkeypatch, {})

    prompt = calls[0][1]
    assert tag_review.guide_fallback_rules(tag_review.DEFAULT_GUIDE) in prompt
    assert "Tag list: LLM Agent, Image Generation, Data Attribution" in prompt
    assert "subjects: math.GR; cs.AI" in prompt and "comments: 9 pages" in prompt
    assert "paper 2606.00005: you answered 'Power Measurement'" in calls[1][1]
    assert counts == {"agree": 3, "conflict": 1}
    rows = _rows(review_path)
    assert list(rows[0]) == tag_review.FALLBACK_REVIEW_COLUMNS
    assert [(r["paper"], r["status"], r["suggestion"]) for r in rows] == [
        ("2606.00003", "conflict", ""),
        ("2605.00002", "agree", "Image Generation"),
        ("2606.00001", "agree", "none"),
        ("2606.00005", "agree", "LLM Agent"),
    ]


def test_fallback_apply_adds_the_chosen_tags(untagged, monkeypatch):
    posts, tags, todos, pages = untagged
    _reviewed_fallback(untagged, monkeypatch, {"2605.00002": "ok", "2606.00001": "ok", "2606.00005": "ok"})
    before = (posts / "2026-06-01-cs.AI.md").read_text(encoding="utf-8")

    dry = tag_review.fallback_apply(posts, tags, todos, "2026-12-02", dry_run=True)
    assert (posts / "2026-06-01-cs.AI.md").read_text(encoding="utf-8") == before
    result = tag_review.fallback_apply(posts, tags, todos, "2026-12-02")

    assert dry.counts == result.counts == {"one": 2, "none": 1}
    assert (result.added, result.none, result.pending) == (
        {"2605.00002": ["Image Generation"], "2606.00005": ["LLM Agent"]}, ["2606.00001"], ["2606.00003"])
    # Added after the current tags, in every post of the paper.
    assert _tag_lines(posts / BLOCKED_POST)[1] == "- **Tags**: Computer Vision, Visual Illusion, Image Generation"
    assert _tag_lines(posts / "2026-06-01-cs.AI.md") == [
        "- **Tags**: Group Theory",
        "- **Tags**: Visual Illusion, Image Generation",
        "- **Tags**: History of Computing",
        "- **Tags**: LLM Agent, Group Theory",
    ]
    assert _tag_lines(posts / "2026-06-02-cs.AR.md") == ["- **Tags**: Power Measurement, LLM Agent"]
    log = [json.loads(line) for line in tags.with_name("tag_log.jsonl").read_text(encoding="utf-8").splitlines()]
    assert log[0] == {
        "event": "rewrite", "date": "2026-12-02", "batch": "fallback", "post": BLOCKED_POST, "paper": "2605.00002",
        "from": None, "decision": "fallback", "to": ["Image Generation"],
        "before": ["Computer Vision", "Visual Illusion"], "after": ["Computer Vision", "Visual Illusion", "Image Generation"],
    }
    assert len(log) == 3
    record = json.loads(tags.with_name(tag_review.DECISIONS_NAME).read_text(encoding="utf-8"))
    review = record["reviews"][-1]
    assert review["kind"] == "fallback" and (review["none"], review["pending"]) == (["2606.00001"], ["2606.00003"])
    # The drop it blocked can be done now.
    retried = tag_review.retry_drops(posts, tags, "2026-12-02")
    assert "2605.00002" in [d["paper"] for d in retried.done] and not retried.still
    # The next export skips the paper decided none and brings back the one left blank.
    state_path, agent_path = _fallback_export(untagged, "2026-12-09")
    assert [r["paper"] for r in _rows(agent_path)] == ["2606.00003"]


# ---------------------------------------------------------------------------
# mapping tidy-up
# ---------------------------------------------------------------------------

@pytest.fixture
def mapped(tmp_path):
    todos = tmp_path / "todos"
    todos.mkdir()
    tags = tmp_path / "tags.json"
    tags.write_text(json.dumps({"tags": ["KV Cache", "Code Agent", "Model Calibration", "Building Information Modeling",
                                         "Image Generation", "LLM Evaluation"]}), encoding="utf-8")
    (tmp_path / "tag_mapping.json").write_text(json.dumps({
        "mapping": {
            "KV Cache": "KV Cache", "KV Cache Management": "KV Cache", "Code Agents": "Code Agent",
            "BIM": "Building Information Modeling", "Image Synthesis": "Image Generation",
            "LLM Ensemble": "LLM Evaluation", "Agent Theory": "Agency Theory",
            "Confidence Calibration": "Model Calibration",
        },
        "reason": {"KV Cache Management": "prefix", "Code Agents": "family", "BIM": "spelling",
                   "Image Synthesis": "review", "LLM Ensemble": "family", "Agent Theory": "review",
                   "Confidence Calibration": "review"},
    }), encoding="utf-8")
    tags.with_name(tag_review.DECISIONS_NAME).write_text(json.dumps({"decisions": {
        "Image Synthesis": {"decision": "alias:Image Generation", "batch": 1}}}), encoding="utf-8")
    (todos / tag_review.MERGE_REVIEW).write_text(
        "old\tmerged_into\treason\tpost_uses\tmodel_uses_since_0910\tsuggestion\treadd\tnote\tdecision\n"
        "KV Cache Management\tKV Cache\tprefix\t18\t0\tkeep\t\t\tkeep\n"
        "LLM Ensemble\tLLM Evaluation\tfamily\t9\t2\trevert\t\t\tkeep\n"
        "Agent Theory\tLLM Agent\tfamily\t1\t0\tkeep\t\t\tretarget:Agency Theory\n", encoding="utf-8")
    (todos / tag_review.PRUNE_REVIEW).write_text(
        "tag\tdecision\tnotes\nConfidence Calibration\tremove\t并入 Model Calibration\n", encoding="utf-8")
    return tags, todos


def test_mapping_export_reviews_only_semantic_merges(mapped):
    tags, todos = mapped
    state_path, agent_path = tag_review.mapping_export(tags, todos, "2026-12-05")

    rows = _rows(agent_path)
    assert list(rows[0]) == tag_review.MAPPING_AGENT_COLUMNS
    assert [(r["old"], r["target"], r["target_listed"]) for r in rows] == [
        ("KV Cache Management", "KV Cache", "yes"), ("LLM Ensemble", "LLM Evaluation", "yes"),
        ("Agent Theory", "Agency Theory", "no"), ("Confidence Calibration", "Model Calibration", "yes"),
    ]
    assert rows[0]["merged_as"].startswith("prefix") and rows[0]["prior"] == "2026-11-27/28 合并复核：keep"
    assert rows[1]["model_outputs_since_0910"] == "2"
    assert rows[3]["prior"] == "2026-11-28 剪枝复核 notes：并入 Model Calibration"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    # Spellings tag_dedupe_key covers go; BIM and decided aliases stay without review.
    assert state["without_review"] == {"spelling": ["Code Agents"], "decided_alias": ["Image Synthesis"],
                                       "kept_without_review": ["BIM"]}
    assert state["identity_entries"] == 1


def test_mapping_decisions(mapped):
    row = {"target": "Agency Theory", "target_listed": "no"}
    assert tag_review.parse_mapping_decision(" Map ", row) == "map"
    with pytest.raises(ValueError, match="alias needs a listed target"):
        tag_review.parse_mapping_decision("alias", row)
    with pytest.raises(ValueError, match="is not alias or map"):
        tag_review.parse_mapping_decision("keep", row)


def test_mapping_rounds_are_compared(mapped, monkeypatch):
    tags, todos = mapped
    _, agent_path = tag_review.mapping_export(tags, todos, "2026-12-05")
    lines = agent_path.read_text(encoding="utf-8").splitlines()
    picks = {"KV Cache Management": "alias", "LLM Ensemble": "map", "Agent Theory": "map",
             "Confidence Calibration": "alias"}
    agent_path.write_text("\n".join([lines[0]] + [
        "\t".join(line.split("\t")[:-2] + [picks[line.split("\t")[0]], "理由"]) for line in lines[1:]
    ]) + "\n", encoding="utf-8")
    monkeypatch.setenv("ARXIV_UPDATE_KEY", "k")
    monkeypatch.setenv("ARXIV_UPDATE_API", "http://unused")
    monkeypatch.setenv("ARXIV_UPDATE_MODEL", "test-model")
    prompts = []

    def fake_call_llm(messages, api, key, model, logger, batch_num=0, debug_dir=None, batch_label=None,
                      expected_ids=None, validate=None):
        prompts.append(messages[-1]["content"])
        # Row 3 (Agent Theory) first comes back as an alias, which its unlisted target forbids.
        answer = {1: "alias", 2: "map", 3: "alias", 4: "map"} if len(prompts) == 1 else {3: "map"}
        return validate({"decisions": [{"row": r, "decision": d, "reason": "r"} for r, d in answer.items()]}), {}

    monkeypatch.setattr(arxiv_daily, "call_llm", fake_call_llm)
    tag_review.mapping_propose(todos, todos, engine="pipeline")
    review_path, counts = tag_review.mapping_merge(todos)

    assert tag_review.guide_mapping_rules(tag_review.DEFAULT_GUIDE) in prompts[0]
    assert "[3] Agent Theory -> Agency Theory (target listed: no" in prompts[0]
    assert "Agent Theory: you answered 'alias'" in prompts[1]
    assert counts == {"agree": 3, "conflict": 1}
    assert [(r["old"], r["status"], r["suggestion"]) for r in _rows(review_path)] == [
        ("Confidence Calibration", "conflict", ""), ("KV Cache Management", "agree", "alias"),
        ("LLM Ensemble", "agree", "map"), ("Agent Theory", "agree", "map"),
    ]


def test_the_model_gets_the_mapping_rules_only():
    rules = tag_review.guide_mapping_rules(tag_review.DEFAULT_GUIDE)
    assert rules.startswith("## 10. ") and "`alias`" in rules and "## 11. " not in rules


def test_apply_needs_a_tidy_mapping_for_aliases(reviewed):
    _, tags, _ = reviewed
    tags.with_name("tag_mapping.json").write_text(json.dumps({
        "mapping": {"Image Synthesis": "Image Synthesis"}, "identity": ["Image Synthesis"]}), encoding="utf-8")
    with pytest.raises(tag_review.ReviewError, match="run mapping-apply before applying aliases"):
        _apply(reviewed)


def _mapping_reviewed(mapped, monkeypatch, decisions):
    tags, todos = mapped
    _, agent_path = tag_review.mapping_export(tags, todos, "2026-12-05")
    lines = agent_path.read_text(encoding="utf-8").splitlines()
    agent_path.write_text("\n".join([lines[0]] + [
        "\t".join(line.split("\t")[:-2] + ["map", "理由"]) for line in lines[1:]]) + "\n", encoding="utf-8")
    monkeypatch.setenv("ARXIV_UPDATE_KEY", "k")
    monkeypatch.setenv("ARXIV_UPDATE_API", "http://unused")
    monkeypatch.setenv("ARXIV_UPDATE_MODEL", "test-model")
    monkeypatch.setattr(arxiv_daily, "call_llm", lambda messages, *a, validate=None, **k: (validate(
        {"decisions": [{"row": i, "decision": "map", "reason": "r"} for i in range(1, 5)]}), {}))
    tag_review.mapping_propose(todos, todos, engine="pipeline")
    review_path, _ = tag_review.mapping_merge(todos)
    rows = tag_review._read_tsv(review_path)
    for row in rows:
        row["decision"] = decisions.get(row["old"], "ok")
    tag_review._write_tsv(review_path, tag_review.MAPPING_REVIEW_COLUMNS, rows)
    return tags, todos


def test_mapping_apply_keeps_only_aliases(mapped, monkeypatch):
    tags, todos = _mapping_reviewed(mapped, monkeypatch, {"KV Cache Management": "alias", "LLM Ensemble": ""})
    files = {p: p.read_text(encoding="utf-8") for p in tags.parent.rglob("*") if p.is_file()}
    assert tag_review.mapping_apply(tags, todos, "2026-12-06", dry_run=True).maps == [
        "Agent Theory", "Confidence Calibration"]
    assert {p: p.read_text(encoding="utf-8") for p in tags.parent.rglob("*") if p.is_file()} == files

    result = tag_review.mapping_apply(tags, todos, "2026-12-06")

    data = json.loads(tags.with_name("tag_mapping.json").read_text(encoding="utf-8"))
    # LLM Ensemble was left blank, so it keeps renaming; Code Agents is a spelling.
    assert data == {"notes": tag_review.MAPPING_NOTES, "mapping": {
        "BIM": "Building Information Modeling", "Image Synthesis": "Image Generation",
        "KV Cache Management": "KV Cache", "LLM Ensemble": "LLM Evaluation"}}
    assert result.removed == {"identity": 1, "spelling": 1, "map": 2}
    record = json.loads(tags.with_name(tag_review.DECISIONS_NAME).read_text(encoding="utf-8"))
    assert record["decisions"]["Agent Theory"]["decision"] == "map:Agency Theory"
    assert record["decisions"]["LLM Ensemble"]["notes"] == "复核时留空，照现状保留"
    assert record["decisions"]["BIM"]["decision"] == "alias:Building Information Modeling"
    assert record["reviews"][-1]["kind"] == "mapping" and record["reviews"][-1]["mapping_entries"] == 4
    assert tag_review.mapping_is_tidy(tags)


def test_mapping_change_is_checked():
    old = {"A": "X", "a": "A", "B": "Y"}
    tag_review.check_mapping_change(old, {"A": "X"}, {"B"}, {"x", "y", "a"})
    with pytest.raises(tag_review.ReviewError, match="'B' -> 'Y' would stop being renamed"):
        tag_review.check_mapping_change(old, {"A": "X"}, set(), {"x", "y", "a"})
    with pytest.raises(tag_review.ReviewError, match="'C' -> 'X' is new"):
        tag_review.check_mapping_change(old, {"A": "X", "C": "X"}, {"B"}, {"x", "y", "a"})


# ---------------------------------------------------------------------------
# Codex as the model round
# ---------------------------------------------------------------------------

def _fake_codex(monkeypatch, answers, log="log"):
    """answers(prompt) -> the JSON Codex writes; returns the codex exec calls with their workspace's files."""
    calls = []

    def fake_run(cmd, input=None, capture_output=False, text=False, timeout=None, check=False):
        if cmd[:2] == ["codex", "--version"]:
            return subprocess.CompletedProcess(cmd, 0, "codex-cli 9.9.9\n", "")
        workspace = Path(cmd[cmd.index("-C") + 1])
        calls.append((cmd, input, sorted(str(p.relative_to(workspace)) for p in workspace.rglob("*") if p.is_file())))
        out = Path(cmd[cmd.index("-o") + 1])
        out.write_text(json.dumps(answers(input)), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "", log)

    monkeypatch.setattr(tag_review.subprocess, "run", fake_run)
    return calls


def test_codex_answers_the_model_round_read_only(site, monkeypatch):
    _, tags, todos = site
    state_path, agent_path = _export(site)
    _fill_agent(agent_path, ALL_VALID)
    calls = _fake_codex(monkeypatch, lambda prompt: {"decisions": [
        {"tag": t, "decision": d, "reason": "r"} for t, d in ALL_VALID.items()]})

    posts, _, _ = site
    tag_review.propose(1, tags, todos, todos, posts_dir=posts)

    cmd, prompt, files = calls[0]
    assert cmd[:7] == ["codex", "exec", "-s", "read-only", "--ephemeral", "--skip-git-repo-check", "-C"]
    assert cmd[-1] == "-"
    # It works in a copy holding only the posts and the tag list, removed afterwards.
    assert files == ["_posts/" + p.name for p in sorted(posts.glob("*.md"))] + ["data/tags.json"]
    assert not Path(cmd[cmd.index("-C") + 1]).exists()
    schema = json.loads(Path(cmd[cmd.index("--output-schema") + 1]).read_text(encoding="utf-8"))
    assert schema["required"] == ["decisions"]
    assert "Use only the files in the current directory" in prompt and "offlist-tag-review" not in prompt
    assert tag_review.guide_rules(tag_review.DEFAULT_GUIDE) in prompt
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["model"]["name"] == "codex (codex-cli 9.9.9)" and state["status"] == "proposed"
    assert {t: d["decision"] for t, d in state["model"]["decisions"].items()} == ALL_VALID


def test_codex_is_asked_again_with_the_errors(site, monkeypatch):
    _, tags, todos = site
    state_path, agent_path = _export(site)
    _fill_agent(agent_path, ALL_VALID)
    calls = _fake_codex(monkeypatch, lambda prompt: {"decisions": [
        {"tag": t, "decision": ("map:Nope" if t == "Image Synthesis" and "invalid" not in prompt else d), "reason": "r"}
        for t, d in ALL_VALID.items()]})

    tag_review.propose(1, tags, todos, todos, posts_dir=site[0])

    assert len(calls) == 2 and "Image Synthesis: you answered 'map:Nope'" in calls[1][1]
    decisions = json.loads(state_path.read_text(encoding="utf-8"))["model"]["decisions"]
    assert decisions["Image Synthesis"]["decision"] == "map:Image Generation"


def test_again_keeps_the_earlier_model_round(site, monkeypatch):
    _, tags, todos = site
    state_path, agent_path = _export(site)
    _fill_agent(agent_path, ALL_VALID)
    _scripted_model(monkeypatch, lambda call, content: ALL_VALID)
    tag_review.propose(1, tags, todos, todos, engine="pipeline")
    tag_review.merge(1, tags, todos)
    _fake_codex(monkeypatch, lambda prompt: {"decisions": [
        {"tag": t, "decision": "drop", "reason": "r"} for t in ALL_VALID]})
    with pytest.raises(tag_review.ReviewError, match="finished model round"):
        tag_review._restart_model_round(state_path, {"status": "exported"}, todos / "none.tsv")

    tag_review.propose(1, tags, todos, todos, again=True, posts_dir=site[0])

    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["model_runs"][0]["name"] == "test-model" and state["model"]["name"].startswith("codex")
    _, counts = tag_review.merge(1, tags, todos)
    assert counts == {"conflict": 2, "agree": 1}


def test_again_refuses_once_decisions_are_filled(site, monkeypatch):
    _, tags, todos = site
    _, agent_path = _export(site)
    _fill_agent(agent_path, ALL_VALID)
    _scripted_model(monkeypatch, lambda call, content: ALL_VALID)
    tag_review.propose(1, tags, todos, todos, engine="pipeline")
    review_path, _ = tag_review.merge(1, tags, todos)
    rows = tag_review._read_tsv(review_path)
    rows[0]["decision"] = "ok"
    tag_review._write_tsv(review_path, tag_review.REVIEW_COLUMNS, rows)

    with pytest.raises(tag_review.ReviewError, match="already has final decisions"):
        tag_review.propose(1, tags, todos, todos, again=True, posts_dir=site[0])


def test_a_resumed_round_keeps_its_engine(site, monkeypatch):
    _, tags, todos = site
    state_path, agent_path = _export(site)
    _fill_agent(agent_path, ALL_VALID)
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["model"] = {"name": "test-model", "decisions": {"Image Synthesis": {"decision": "drop", "reason": "r"}}}
    state_path.write_text(json.dumps(state), encoding="utf-8")
    _fake_codex(monkeypatch, lambda prompt: {"decisions": []})

    with pytest.raises(tag_review.ReviewError, match="saved answers come from 'test-model'"):
        tag_review.propose(1, tags, todos, todos, posts_dir=site[0])


def test_a_codex_round_that_saw_the_review_files_is_not_used(site, monkeypatch):
    posts, tags, todos = site
    state_path, agent_path = _export(site)
    _fill_agent(agent_path, ALL_VALID)
    _fake_codex(monkeypatch, lambda prompt: {"decisions": [
        {"tag": t, "decision": d, "reason": "r"} for t, d in ALL_VALID.items()]},
        log="exec rg -n Image /home/x/pipeline/docs/todos/2026-11-29-offlist-tag-review-01.agent.tsv")

    with pytest.raises(tag_review.ReviewError, match="is not blind"):
        tag_review.propose(1, tags, todos, todos, posts_dir=posts)

    # Nothing of that round is saved.
    assert "model" not in json.loads(state_path.read_text(encoding="utf-8"))


def test_a_name_on_one_paper_cannot_split(site, monkeypatch):
    posts, tags, todos = site
    # Computer Vision is used once; LLM Pruning twice, but both times on the same paper.
    _post(posts, "2026-07-03-cs.AI.md", [("2607.00002", "E", "LLM Pruning")])
    state_path, agent_path = _export(site)
    counts = {r["tag"]: (r["uses"], r["paper_count"]) for r in _rows(agent_path)}
    assert counts["Computer Vision"] == ("1", "1") and counts["LLM Pruning"] == ("2", "1")
    prompt = tag_review._model_messages(
        json.loads(state_path.read_text(encoding="utf-8"))["rows"], ["LLM Agent"], "rules", "examples")[1]["content"]
    assert "uses: 2 (cs.AI 2, cs.AR 0) on 1 paper(s)" in prompt
    splits = {"Computer Vision": "split:LLM Agent | Pruning", "LLM Pruning": "split:LLM Agent | Pruning"}
    _fill_agent(agent_path, {**ALL_VALID, **splits})
    _scripted_model(monkeypatch, lambda call, content: (
        {**ALL_VALID, **splits} if call == 1 else {"Computer Vision": "drop", "LLM Pruning": "keep"}))
    tag_review.propose(1, tags, todos, todos, engine="pipeline")
    decided = json.loads(state_path.read_text(encoding="utf-8"))["model"]["decisions"]
    # Asked again.
    assert (decided["Computer Vision"]["decision"], decided["LLM Pruning"]["decision"]) == ("drop", "keep")
    with pytest.raises(tag_review.ReviewError, match="(?s)LLM Pruning: split needs two or more papers.*"
                                                     "Computer Vision: split needs two or more papers"):
        tag_review.merge(1, tags, todos)
    with pytest.raises(tag_review.ReviewError, match="LLM Pruning: split needs two or more papers"):
        tag_review.final_decisions(
            [{"tag": "LLM Pruning", "uses": "2", "paper_count": "1", "decision": "split:LLM Agent | Pruning"}],
            ["LLM Agent", "Pruning"])
    # Two papers can split, however few the uses.
    decisions, _ = tag_review.final_decisions(
        [{"tag": "LLM Pruning", "uses": "2", "paper_count": "2", "decision": "split:LLM Agent | Pruning"}],
        ["LLM Agent", "Pruning"])
    assert decisions == {"LLM Pruning": "split:LLM Agent | Pruning"}

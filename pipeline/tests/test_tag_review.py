"""Tests for tag_review.py: batches of off-list tags, reviewed in independent rounds."""
import json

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
    assert (synth["uses"], synth["cs_ai"], synth["cs_ar"]) == ("4", "3", "1")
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

    with pytest.raises(tag_review.ReviewError, match="has not decided 3 name"):
        tag_review.propose(1, tags, todos, todos)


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
    tag_review.propose(1, tags, todos, todos)
    return prompts


def test_rounds_agree_whatever_the_order_of_targets(site, monkeypatch):
    posts, tags, todos = site
    tags.write_text(json.dumps({"tags": ["LLM Agent", "Image Generation", "Pruning", "Generative Model"]}),
                    encoding="utf-8")
    _, agent_path = _export(site)
    _fill_agent(agent_path, {"Image Synthesis": "map:Image Generation + Generative Model",
                             "Computer Vision": "drop", "LLM Pruning": "split:Pruning | LLM Agent"})
    _propose(site, monkeypatch, {"Image Synthesis": "map:generative model+image generation",
                                 "Computer Vision": "drop", "LLM Pruning": "split:LLM Agent | Pruning"})

    review_path, counts = tag_review.merge(1, tags, todos)

    assert counts == {"agree": 3}
    suggestions = {r["tag"]: r["suggestion"] for r in _rows(review_path)}
    assert suggestions["Image Synthesis"] == "map:Generative Model + Image Generation"
    assert suggestions["LLM Pruning"] == "split:LLM Agent | Pruning"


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
    agent_path.write_text(agent_path.read_text(encoding="utf-8").replace("\t4\t3\t1\t", "\t5\t3\t1\t"), encoding="utf-8")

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
    tag_review.propose(1, tags, todos, todos)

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

    tag_review.propose(1, tags, todos, todos)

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
    with pytest.raises(tag_review.ReviewError, match="3 decisions are saved"):
        tag_review.propose(1, tags, todos, todos)

    calls = _scripted_model(monkeypatch, lambda call, content: {"Image Synthesis": "map:Image Generation"})
    tag_review.propose(1, tags, todos, todos)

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

    tag_review.propose(1, tags, todos, todos)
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
    with pytest.raises(tag_review.ReviewError, match="2 decisions are saved, run propose again"):
        tag_review.propose(1, tags, todos, todos)
    assert json.loads(state_path.read_text(encoding="utf-8"))["status"] == "exported"

    calls = _scripted_model(monkeypatch, lambda call, content: {"LLM Pruning": "keep"})
    tag_review.propose(1, tags, todos, todos)

    assert [c[0] for c in calls] == ["tag_review_01_row003"]
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["status"] == "proposed" and set(state["model"]["decisions"]) == set(ALL_VALID)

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

    with pytest.raises(ValueError, match="no decision for \\['LLM Pruning'\\]"):
        check({"decisions": [{"tag": "Image Synthesis", "decision": "drop", "reason": "r"}]})
    with pytest.raises(ValueError, match="unknown tag"):
        check({"decisions": [{"tag": "Other", "decision": "drop"}]})
    with pytest.raises(ValueError, match="not in data/tags.json"):
        check({"decisions": [{"tag": "Image Synthesis", "decision": "map:Nope"},
                             {"tag": "LLM Pruning", "decision": "keep"}]})

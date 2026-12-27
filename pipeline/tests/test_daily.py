"""Tests for daily.py: run every field, validate, commit the day in one commit."""
import subprocess
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import daily
from conftest import SAMPLE_LISTING_HTML

DATE = "2025-04-11"
POSTS = {f"_posts/{DATE}-cs.AR.md", f"_posts/{DATE}-cs.AI.md"}


def _git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True,
    ).stdout


def _commit_count(repo):
    return int(_git(repo, "rev-list", "--count", "HEAD"))


@pytest.fixture
def site(tmp_path, monkeypatch, fake_llm_server):
    api_url, _ = fake_llm_server
    repo = tmp_path / "site"
    (repo / "_posts").mkdir(parents=True)
    (repo / "data").mkdir()
    (repo / "data" / "tags.json").write_text('{"tags": ["LLM Reasoning"]}\n', encoding="utf-8")
    (repo / "data" / "venue_abbreviations.json").write_text(
        '{"aliases": {}, "full_names": {}}\n', encoding="utf-8",
    )
    (repo / "_posts" / ".keep").write_text("", encoding="utf-8")
    (tmp_path / "no-hooks").mkdir()
    _git(tmp_path, "init", "-q", str(repo))
    for key, value in [
        ("user.name", "Test"), ("user.email", "test@example.com"),
        ("commit.gpgsign", "false"), ("core.hooksPath", str(tmp_path / "no-hooks")),
    ]:
        _git(repo, "config", key, value)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "chore: init")

    cache = tmp_path / "cache"
    for field in ("cs.AI", "cs.AR"):
        (cache / "pages" / field).mkdir(parents=True)
        (cache / "pages" / field / f"{DATE}.html").write_text(SAMPLE_LISTING_HTML, encoding="utf-8")

    monkeypatch.setenv("ARXIV_UPDATE_KEY", "test-key")
    monkeypatch.setenv("ARXIV_UPDATE_API", api_url)
    monkeypatch.setenv("ARXIV_UPDATE_MODEL", "test-model")
    return repo, cache


def _run(site, *extra):
    repo, cache = site
    return daily.main([*extra, "--repo", str(repo), "--date", DATE, "--cache-dir", str(cache)])


def _skipped_summaries(repo):
    return [
        {"field": f, "listing_date": DATE, "output_file": str(repo / f"_posts/{DATE}-{f}.md"), "total": 4, "skipped": True}
        for f in ("cs.AR", "cs.AI")
    ]


def test_commits_both_posts_and_changed_data_in_one_commit(site, capsys):
    repo, _ = site

    assert _run(site) == 0

    assert _commit_count(repo) == 2
    files = set(_git(repo, "show", "--name-only", "--format=", "HEAD").split())
    assert POSTS <= files <= POSTS | {daily.TAGS_FILE, daily.VENUES_FILE}
    assert daily.TAGS_FILE in files
    message = _git(repo, "log", "-1", "--format=%B")
    assert message.startswith(f"feat(posts): add arXiv posts for {DATE}\n\n")
    assert "cs.AR: 4 papers, 0 summaries reused" in message
    # cs.AI runs second on the same listing, so it keeps every cs.AR summary.
    assert "cs.AI: 4 papers, 4 summaries reused" in message
    assert "New tags: AI Evaluation" in message
    assert _git(repo, "log", "-1", "--format=%ad", "--date=iso").strip().endswith("+0800")
    assert _git(repo, "status", "--porcelain") == ""
    assert "Not pushed" in capsys.readouterr().out


def test_staged_changes_stop_the_run_before_any_field(site):
    repo, _ = site
    (repo / "notes.txt").write_text("draft", encoding="utf-8")
    _git(repo, "add", "notes.txt")

    assert _run(site) == 1

    assert _commit_count(repo) == 1
    assert not list((repo / "_posts").glob("*.md"))


def test_failed_field_commits_nothing_and_stops(site):
    repo, cache = site
    (cache / "pages" / "cs.AR" / f"{DATE}.html").unlink()

    assert _run(site) == 1

    assert _commit_count(repo) == 1
    assert not (repo / f"_posts/{DATE}-cs.AI.md").exists()


def test_no_commit_leaves_the_result_in_the_working_tree(site, capsys):
    repo, _ = site

    assert _run(site, "--no-commit") == 0

    assert _commit_count(repo) == 1
    assert {f"_posts/{p.name}" for p in (repo / "_posts").glob("*.md")} == POSTS
    assert "Not committed" in capsys.readouterr().out


def test_posts_left_uncommitted_by_an_earlier_run_are_committed(site):
    repo, _ = site
    assert _run(site, "--no-commit") == 0

    commit = daily.commit_day(repo, _skipped_summaries(repo), ["cs.AR: 4 papers (post from an earlier run)"])

    assert commit is not None and commit.endswith(f"feat(posts): add arXiv posts for {DATE}")
    assert POSTS <= set(_git(repo, "show", "--name-only", "--format=", "HEAD").split())


def test_description_lists_tags_dropped_since_head(site):
    repo, _ = site
    (repo / daily.TAGS_FILE).write_text('{"tags": []}\n', encoding="utf-8")

    assert "Tags dropped after probation: LLM Reasoning" in daily.describe(repo, [])


def test_description_lists_tags_kept_after_probation(site):
    repo, _ = site
    (repo / daily.TAGS_FILE).write_text(
        '{"tags": ["LLM Reasoning", "Kept", "Waiting"], "probation": {"Kept": "2026-11-02", "Waiting": "2026-11-20"}}\n',
        encoding="utf-8",
    )
    _git(repo, "commit", "-q", "-am", "chore: probation")
    (repo / daily.TAGS_FILE).write_text(
        '{"tags": ["LLM Reasoning", "Kept", "Waiting"], "probation": {"Waiting": "2026-11-20"}}\n',
        encoding="utf-8",
    )

    body = daily.describe(repo, [])

    assert "Tags kept after probation: Kept" in body
    assert not any(line.startswith("Tags dropped") for line in body)


def test_mapped_tags_are_logged_and_committed(site):
    # The fake model tags every paper "LLM Reasoning", "AI Evaluation".
    repo, _ = site
    (repo / "data" / "tag_mapping.json").write_text(
        '{"mapping": {"AI Evaluation": "LLM Reasoning"}}\n', encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "chore: mapping")

    assert _run(site) == 0

    assert daily.TAG_LOG_FILE in _git(repo, "show", "--name-only", "--format=", "HEAD").split()
    message = _git(repo, "log", "-1", "--format=%B")
    # Only cs.AR asks the model; cs.AI reuses its summaries, which logs nothing.
    assert "Tags mapped: AI Evaluation -> LLM Reasoning (4)" in message
    assert "New tags" not in message
    assert _git(repo, "status", "--porcelain") == ""


def test_nothing_is_committed_when_the_posts_are_already_committed(site):
    repo, _ = site
    assert _run(site) == 0

    assert daily.commit_day(repo, _skipped_summaries(repo), []) is None
    assert _commit_count(repo) == 2


def _local(text):
    return datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo(daily.COMMIT_TZ))


# 2026-12-21 is a Monday, 2026-12-26 a Saturday.
@pytest.mark.parametrize("now, resume", [
    ("2026-12-21 07:50", None),
    ("2026-12-21 08:25", None),                # exactly the margin before the first peak
    ("2026-12-21 08:26", "2026-12-21 12:00"),
    ("2026-12-21 11:59", "2026-12-21 12:00"),
    ("2026-12-21 12:00", None),
    ("2026-12-21 13:25", None),
    ("2026-12-21 13:26", "2026-12-21 18:00"),
    ("2026-12-21 17:59", "2026-12-21 18:00"),
    ("2026-12-21 18:00", None),
    ("2026-12-25 10:00", "2026-12-25 12:00"),  # Friday
    ("2026-12-26 10:00", None),
])
def test_off_peak_from(now, resume):
    expected = _local(resume) if resume else None

    assert daily.off_peak_from(_local(now)) == expected
    assert daily.off_peak_from(_local(now).astimezone(timezone.utc)) == expected


def test_every_scheduled_check_is_off_peak():
    """Monday to Friday, every 15 minutes from 12:05 to 13:20 and from 18:05 to 23:50."""
    checks = [
        _local(f"2026-12-{day} {start}") + timedelta(minutes=15 * i)
        for day in range(21, 26) for start, count in (("12:05", 6), ("18:05", 24)) for i in range(count)
    ]
    assert {f"{c:%H:%M}" for c in checks} >= {"12:05", "13:20", "18:05", "23:50"}
    assert max(f"{c:%H:%M}" for c in checks) == "23:50"

    # A scheduler may start a check a little late.
    assert [c for c in checks if daily.off_peak_from(c + timedelta(minutes=2))] == []


def test_off_peak_option_runs_nothing_in_peak_hours(site, monkeypatch, capsys):
    repo, _ = site
    monkeypatch.setattr(daily, "off_peak_from", lambda now: _local("2026-12-21 12:00"))

    assert _run(site, "--off-peak") == 0

    assert _commit_count(repo) == 1
    assert not list((repo / "_posts").glob("*.md"))
    assert "Off-peak from 2026-12-21 12:00." in capsys.readouterr().out


def test_off_peak_option_runs_in_off_peak_hours(site, monkeypatch):
    repo, _ = site
    monkeypatch.setattr(daily, "off_peak_from", lambda now: None)

    assert _run(site, "--off-peak") == 0

    assert _commit_count(repo) == 2


def test_peak_hours_do_not_matter_without_the_option(site, monkeypatch):
    repo, _ = site
    monkeypatch.setattr(daily, "off_peak_from", lambda now: _local("2026-12-21 12:00"))

    assert _run(site) == 0

    assert _commit_count(repo) == 2

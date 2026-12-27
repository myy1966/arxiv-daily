"""Tests for docker/scheduler.py, with a local remote and a stand-in for daily.py."""
import json
import subprocess
from datetime import date, datetime, timedelta

import pytest

import daily
import scheduler

DAY = date(2026, 12, 21)  # a Monday
POSTS = {f"_posts/{DAY}-cs.AR.md", f"_posts/{DAY}-cs.AI.md"}
STUB_DAILY = '''
import os, subprocess, sys
from pathlib import Path

repo = Path(__file__).resolve().parent.parent
with open(os.environ["STUB_LOG"], "a") as f:
    print(*sys.argv[1:], file=f)
mode = os.environ["STUB_MODE"]
if mode == "hang":
    import time
    time.sleep(60)
if mode == "no-listing":
    sys.exit(0)
(repo / "_posts" / f"{os.environ['STUB_DAY']}-cs.AR.md").write_text("post")
if mode == "fail":
    sys.exit(1)
(repo / "_posts" / f"{os.environ['STUB_DAY']}-cs.AI.md").write_text("post")
(repo / "data" / "tags.json").write_text("tags of the run")
subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "posts"], check=True)
'''


def _git(repo, *args):
    identity = ["-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "core.hooksPath=/dev/null"]
    return subprocess.run(["git", "-C", str(repo), *identity, *args], capture_output=True, text=True, check=True).stdout


@pytest.fixture
def remote(tmp_path):
    """A bare remote and `edit`, which commits a file to it from another clone."""
    bare, other = tmp_path / "remote.git", tmp_path / "other"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    _git(tmp_path, "init", "-q", "-b", "main", str(other))
    _git(other, "remote", "add", "origin", str(bare))

    def edit(path, text):
        if (bare / "refs/heads/main").exists() or (bare / "packed-refs").exists():
            _git(other, "pull", "-q", "origin", "main")
        (other / path).parent.mkdir(parents=True, exist_ok=True)
        (other / path).write_text(text, encoding="utf-8")
        _git(other, "add", "-A")
        _git(other, "commit", "-q", "-m", f"edit {path}")
        _git(other, "push", "-q", "origin", "HEAD:main")

    edit("pipeline/daily.py", STUB_DAILY)
    edit("_posts/.keep", "")
    edit("data/tags.json", "tags")
    return bare, edit


@pytest.fixture
def env(tmp_path, remote):
    return {
        "PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(tmp_path),
        "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
        "GIT_REMOTE": f"file://{remote[0]}", "GIT_USER_NAME": "Bot", "GIT_USER_EMAIL": "bot@example.com",
        "ARXIV_UPDATE_KEY": "test-key", "ARXIV_UPDATE_API": "http://127.0.0.1:1/v1", "ARXIV_UPDATE_MODEL": "m",
        "AUTO_PUSH": "true",
        "STUB_LOG": str(tmp_path / "stub.log"), "STUB_MODE": "ok", "STUB_DAY": str(DAY),
    }


@pytest.fixture
def make(tmp_path, env):
    data = tmp_path / "data"
    data.mkdir()
    return lambda **changes: scheduler.Service(data, env | changes)


def _runs(env):
    try:
        return open(env["STUB_LOG"]).read().splitlines()
    except FileNotFoundError:
        return []


def _files(remote):
    return set(_git(remote[0], "ls-tree", "-r", "--name-only", "main").split())


def _status(service):
    return json.loads(service.status_file.read_text())


# -- schedule --------------------------------------------------------------


def test_checks_of_a_weekday():
    checks = [f"{c:%H:%M}" for c in scheduler.checks_on(DAY)]

    assert checks[:6] == ["12:05", "12:20", "12:35", "12:50", "13:05", "13:20"]
    assert checks[6:8] == ["18:05", "18:20"] and checks[-1] == "23:50"
    assert len(checks) == 30


def test_no_checks_on_weekends():
    assert scheduler.checks_on(date(2026, 12, 26)) == scheduler.checks_on(date(2026, 12, 27)) == []


def test_checks_are_outside_the_peak_hours_of_daily():
    for check in scheduler.checks_on(DAY):
        assert daily.off_peak_from(check + timedelta(minutes=2)) is None


@pytest.mark.parametrize("now, expected", [
    ("2026-12-21 00:00", "2026-12-21 12:05"),
    ("2026-12-21 12:05", "2026-12-21 12:20"),
    ("2026-12-21 13:20", "2026-12-21 18:05"),
    ("2026-12-21 23:50", "2026-12-22 12:05"),
    ("2026-12-25 23:55", "2026-12-28 12:05"),  # Friday night
])
def test_next_check(now, expected):
    def at(text):
        return datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=scheduler.CLOCK)

    assert scheduler.next_check(at(now)) == at(expected)


# -- checks ----------------------------------------------------------------


def test_a_new_listing_is_pushed_and_later_checks_do_nothing(make, env, remote):
    service = make()

    assert service.attempt(service.check, DAY)
    assert service.attempt(service.check, DAY)

    assert POSTS <= _files(remote)
    assert _runs(env) == [f"--cache-dir {service.cache} --off-peak cs.AR cs.AI"]
    status = _status(service)
    assert (status["state"], status["unpushed"], status["error"]) == ("ok", 0, None)
    assert _git(remote[0], "log", "-1", "--format=%an <%ae>", "main").strip() == "Bot <bot@example.com>"


def test_without_auto_push_commits_wait_for_the_push_command(make, remote):
    service = make(AUTO_PUSH="false")

    assert service.attempt(service.check, DAY)
    assert not POSTS & _files(remote)
    assert _status(service)["unpushed"] == 1

    assert service.attempt(service.manual_push)
    assert POSTS <= _files(remote)
    assert _status(service)["unpushed"] == 0


def test_a_failed_check_is_reported_until_one_succeeds(make, env, remote):
    service = make(STUB_MODE="fail")
    assert not service.attempt(service.check, DAY)
    first = _status(service)
    assert first["state"] == "failing" and "daily.py failed (exit 1)" in first["error"]
    assert not service.attempt(service.check, DAY)
    assert _status(service)["failing_since"] == first["failing_since"]
    # The post of the field that worked stays for the next check.
    assert (service.repo / f"_posts/{DAY}-cs.AR.md").exists()

    service.env["STUB_MODE"] = "ok"
    assert service.attempt(service.check, DAY)
    assert _status(service)["state"] == "ok" and _status(service)["failing_since"] is None
    assert POSTS <= _files(remote)


def test_leftovers_are_dropped_when_the_remote_moves(make, env, remote):
    service = make(STUB_MODE="fail")
    service.attempt(service.check, DAY)
    for post in POSTS:
        remote[1](post, "made on another machine")

    assert service.attempt(service.check, DAY)

    assert len(_runs(env)) == 1
    assert (service.repo / f"_posts/{DAY}-cs.AR.md").read_text() == "made on another machine"


def test_leftovers_are_dropped_on_a_new_day(make):
    service = make(STUB_MODE="fail")
    service.attempt(service.check, DAY)

    service.sync(new_day=True)

    assert not (service.repo / f"_posts/{DAY}-cs.AR.md").exists()


def test_waiting_commits_are_rebased_when_the_remote_moves(make, remote):
    service = make(AUTO_PUSH="false")
    service.attempt(service.check, DAY)
    remote[1]("README.md", "changed elsewhere")

    assert service.attempt(service.manual_push)

    assert POSTS | {"README.md"} <= _files(remote)


def test_a_conflict_keeps_the_waiting_commit_and_is_reported(make, remote):
    service = make(AUTO_PUSH="false")
    service.attempt(service.check, DAY)
    remote[1]("data/tags.json", "tags changed elsewhere")

    assert not service.attempt(service.manual_push)

    assert "conflict" in _status(service)["error"]
    assert POSTS <= set(_git(service.repo, "ls-files").split())
    assert _git(service.repo, "status", "--porcelain") == ""


def test_an_unreachable_remote_is_reported(make, env, tmp_path):
    service = make(GIT_REMOTE=f"file://{tmp_path}/missing.git")

    assert not service.attempt(service.check, DAY)

    assert "git clone failed" in _status(service)["error"]
    assert _runs(env) == []


def test_a_killed_git_does_not_block_the_next_check(make):
    service = make()
    service.sync(new_day=True)
    (service.repo / ".git" / "index.lock").write_text("")

    assert service.attempt(service.check, DAY)


def test_a_run_that_hangs_is_stopped(make, monkeypatch):
    monkeypatch.setattr(scheduler, "RUN_TIMEOUT", 0.5)
    service = make(STUB_MODE="hang")

    assert not service.attempt(service.check, DAY)

    assert "did not finish" in _status(service)["error"]


def test_a_second_check_does_not_start_while_one_runs(make, env):
    service = make()

    with service.lock():
        assert not make().attempt(service.check, DAY)

    assert _runs(env) == []


@pytest.mark.parametrize("has_listing, state", [(True, "failing"), (False, "ok")])
def test_the_last_check_reports_a_missed_listing(make, monkeypatch, has_listing, state):
    monkeypatch.setattr(scheduler, "announced", lambda day: has_listing)
    service = make(STUB_MODE="no-listing")

    assert service.attempt(service.check, DAY)  # not the last check: nothing to report yet
    service.attempt(service.check, DAY, True)

    assert _status(service)["state"] == state


def test_start_reports_a_remote_that_refuses_pushes(make, remote):
    service = make()
    assert service.attempt(service.start)

    service.git("remote", "set-url", "--push", "origin", "file:///nowhere.git")
    assert not service.attempt(service.start)
    assert "git push failed" in _status(service)["error"]


def test_manual_run_passes_its_arguments_on(make, env):
    service = make()

    assert service.attempt(service.manual_run, ["--date", "2026-12-18"])

    assert _runs(env) == [f"--cache-dir {service.cache} --date 2026-12-18"]


def test_old_debug_files_are_removed(make):
    service = make()
    for day in ("2026-10-01", "2026-12-20"):
        (service.cache / "debug" / "cs.AI" / day).mkdir(parents=True)

    service.prune_debug(DAY)

    assert [d.name for d in (service.cache / "debug" / "cs.AI").iterdir()] == ["2026-12-20"]


# -- environment and commands ----------------------------------------------


def test_the_key_can_come_from_a_file(make, tmp_path):
    (tmp_path / "key").write_text("from-file\n")

    service = make(ARXIV_UPDATE_KEY="", ARXIV_UPDATE_KEY_FILE=str(tmp_path / "key"))

    assert service.env["ARXIV_UPDATE_KEY"] == "from-file"


@pytest.mark.parametrize("changes, message", [
    ({"ARXIV_UPDATE_KEY": ""}, "ARXIV_UPDATE_KEY"),
    ({"GIT_USER_EMAIL": ""}, "GIT_USER_EMAIL"),
    ({"AUTO_PUSH": "yes"}, "AUTO_PUSH"),
])
def test_wrong_configuration_is_refused(make, changes, message):
    with pytest.raises(scheduler.ConfigError, match=message):
        make(**changes)


def test_status_command(make, monkeypatch, capsys):
    service = make()
    monkeypatch.setenv("DATA_DIR", str(service.data))
    assert scheduler.main(["status"]) == 1  # nothing recorded yet

    service.record(None)
    assert scheduler.main(["status"]) == 0
    service.record("broken")
    assert scheduler.main(["status"]) == 1
    assert "broken" in capsys.readouterr().out

    service.record(None)
    monkeypatch.setattr(scheduler, "STALE_AFTER", timedelta(seconds=-1))
    assert scheduler.main(["status"]) == 1

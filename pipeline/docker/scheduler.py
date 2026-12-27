#!/usr/bin/env python3
"""Run daily.py on schedule in a container, push the result and keep a status file.

    arxiv-daily serve            look for a new listing at the scheduled times (the default)
    arxiv-daily run [ARGS...]    one check now; ARGS go to daily.py, e.g. --date 2026-12-25
    arxiv-daily push             push the commits that wait when AUTO_PUSH is off
    arxiv-daily status           print the status; exit 1 when something needs attention

This file is the only code in the image: the pipeline runs from the clone in
/data/repo, which every check brings up to date first. README.md describes the
volume and the environment.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from collections.abc import Mapping
from datetime import date, datetime, timedelta
from datetime import time as clock_time
from pathlib import Path
from zoneinfo import ZoneInfo

TZ_NAME = "Asia/Singapore"
CLOCK = ZoneInfo(TZ_NAME)
# First and last check of each window, Monday to Friday. All of them are outside
# the LLM API's peak hours (PEAK_HOURS in daily.py).
WINDOWS = [(clock_time(12, 5), clock_time(13, 20)), (clock_time(18, 5), clock_time(23, 50))]
CHECK_EVERY = timedelta(minutes=15)
FIELDS = ["cs.AR", "cs.AI"]

DEFAULT_REMOTE = "git@github.com:myy1966/arxiv-daily.git"
BRANCH = "main"
UPSTREAM = f"origin/{BRANCH}"
DEFAULT_SSH = "ssh -i /run/secrets/deploy_key -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=30"
REQUIRED = ["ARXIV_UPDATE_API", "ARXIV_UPDATE_MODEL", "GIT_USER_NAME", "GIT_USER_EMAIL"]

GIT_TIMEOUT = 1800  # the first clone downloads every post
RUN_TIMEOUT = 3600
HEARTBEAT_EVERY = 300
STALE_AFTER = timedelta(seconds=RUN_TIMEOUT + 2 * GIT_TIMEOUT)
KEEP_DEBUG_DAYS = 60


class ConfigError(Exception):
    pass


class CheckError(Exception):
    pass


def log(message: str) -> None:
    print(f"{datetime.now(CLOCK):%Y-%m-%d %H:%M:%S} {message}", flush=True)


def checks_on(day: date) -> list[datetime]:
    if day.weekday() >= 5:
        return []
    checks = []
    for first, last in WINDOWS:
        at = datetime.combine(day, first, CLOCK)
        while at <= datetime.combine(day, last, CLOCK):
            checks.append(at)
            at += CHECK_EVERY
    return checks


def next_check(now: datetime) -> datetime:
    day = now.astimezone(CLOCK).date()
    while True:
        for at in checks_on(day):
            if at > now:
                return at
        day += timedelta(days=1)


def child_env(env: Mapping[str, str]) -> dict[str, str]:
    """The environment for git and daily.py."""
    child = dict(env)
    key_file = child.pop("ARXIV_UPDATE_KEY_FILE", "")
    if key_file:
        try:
            child["ARXIV_UPDATE_KEY"] = Path(key_file).read_text(encoding="utf-8").strip()
        except OSError as e:
            raise ConfigError(f"cannot read ARXIV_UPDATE_KEY_FILE: {e}") from e
    missing = [name for name in REQUIRED if not child.get(name)]
    if not child.get("ARXIV_UPDATE_KEY"):
        missing.append("ARXIV_UPDATE_KEY or ARXIV_UPDATE_KEY_FILE")
    if missing:
        raise ConfigError("missing environment variables: " + ", ".join(missing))
    for role in ("AUTHOR", "COMMITTER"):
        child[f"GIT_{role}_NAME"] = child["GIT_USER_NAME"]
        child[f"GIT_{role}_EMAIL"] = child["GIT_USER_EMAIL"]
    child["TZ"] = TZ_NAME
    child["GIT_TERMINAL_PROMPT"] = "0"
    child.setdefault("GIT_SSH_COMMAND", DEFAULT_SSH)
    return child


def announced(day: date) -> bool:
    """Whether arXiv published a listing on `day`."""
    request = urllib.request.Request(
        f"https://arxiv.org/catchup/{FIELDS[-1]}/{day}", headers={"User-Agent": "arxiv-daily"},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            html = response.read().decode("utf-8", "replace")
    except OSError as e:
        raise CheckError(f"no post for {day}, and arXiv does not say whether it had a listing: {e}") from e
    found = re.search(r"Total of (\d+) entries", html)
    if not found:
        raise CheckError(f"no post for {day}, and its catchup page has an unknown format")
    return int(found.group(1)) > 0


def read_status(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


class Service:
    def __init__(self, data: Path, env: Mapping[str, str]):
        self.data = data
        self.repo = data / "repo"
        self.cache = data / "cache"
        self.status_file = data / "status.json"
        self.env = child_env(env)
        self.remote = env.get("GIT_REMOTE") or DEFAULT_REMOTE
        push = (env.get("AUTO_PUSH") or "false").lower()
        if push not in ("true", "false"):
            raise ConfigError("AUTO_PUSH must be true or false")
        self.auto_push = push == "true"

    # -- status ----------------------------------------------------------

    def update_status(self, **changes) -> None:
        now = datetime.now(CLOCK)
        status = read_status(self.status_file) | changes
        status["heartbeat_at"] = now.isoformat(timespec="seconds")
        status["next_check_at"] = next_check(now).isoformat(timespec="seconds")
        partial = self.status_file.with_suffix(".tmp")
        partial.write_text(json.dumps(status, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        partial.replace(self.status_file)

    def record(self, error: str | None) -> None:
        now = datetime.now(CLOCK).isoformat(timespec="seconds")
        old = read_status(self.status_file)
        self.update_status(
            state="failing" if error else "ok",
            error=error,
            failing_since=(old.get("failing_since") or now) if error else None,
            checked_at=now,
        )
        log(f"FAILED: {error}" if error else "ok")

    # -- git -------------------------------------------------------------

    def git(self, *args: str, cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess:
        try:
            proc = subprocess.run(
                ["git", "-C", str(cwd or self.repo), *args],
                env=self.env, capture_output=True, text=True, timeout=GIT_TIMEOUT,
            )
        except subprocess.TimeoutExpired as e:
            raise CheckError(f"git {args[0]} did not finish in {GIT_TIMEOUT} seconds") from e
        if check and proc.returncode != 0:
            raise CheckError(f"git {args[0]} failed: {(proc.stderr or proc.stdout).strip()}")
        return proc

    def count(self, commits: str) -> int:
        return int(self.git("rev-list", "--count", commits).stdout)

    def sync(self, new_day: bool) -> None:
        """Bring the clone up to date with the remote.

        Posts that a failed run left uncommitted stay for the next check of the
        same day, which goes on from there. They are dropped on a new day, and
        when the remote has moved: that may be the fix, made on another machine.
        """
        if not (self.repo / ".git").exists():
            log(f"cloning {self.remote}")
            partial = self.data / "repo.partial"
            shutil.rmtree(partial, ignore_errors=True)
            self.git("clone", "-q", "--depth=1", f"--branch={BRANCH}", self.remote, str(partial), cwd=self.data)
            partial.rename(self.repo)
        # Only this service works in the clone, and it holds the lock: this one is a leftover.
        (self.repo / ".git" / "index.lock").unlink(missing_ok=True)
        self.git("fetch", "-q", "origin", BRANCH)
        waiting, behind = self.count(f"{UPSTREAM}..HEAD"), self.count(f"HEAD..{UPSTREAM}")
        if behind or new_day:
            self.git("reset", "-q", "--hard", "HEAD" if waiting else UPSTREAM)
            self.git("clean", "-fdq", "--", "_posts", "data")
        else:
            self.git("reset", "-q")  # daily.py refuses to start with staged files
        if waiting and behind and self.git("rebase", "-q", UPSTREAM, check=False).returncode != 0:
            self.git("rebase", "--abort", check=False)
            raise CheckError(
                f"{waiting} commit(s) in {self.repo} conflict with {UPSTREAM}; rebase and push them by hand"
            )

    def push(self) -> None:
        waiting = self.count(f"{UPSTREAM}..HEAD")
        if waiting:
            self.git("push", "-q", "origin", f"HEAD:{BRANCH}")
            log(f"pushed {waiting} commit(s)")

    def published(self, day: date) -> bool:
        """Whether the posts of `day` are committed for every field."""
        posts = [f"_posts/{day}-{field}.md" for field in FIELDS]
        return len(self.git("ls-files", "--", *posts).stdout.split()) == len(posts)

    # -- checks ----------------------------------------------------------

    @contextlib.contextmanager
    def lock(self):
        with open(self.data / "lock", "w") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise CheckError("another check is still running") from None
            yield

    def run_daily(self, args: list[str]) -> None:
        command = [sys.executable, str(self.repo / "pipeline" / "daily.py"), "--cache-dir", str(self.cache), *args]
        # Its own process group: a timeout has to stop arxiv_daily.py as well.
        proc = subprocess.Popen(command, env=self.env, start_new_session=True)
        try:
            code = proc.wait(timeout=RUN_TIMEOUT)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            raise CheckError(f"daily.py did not finish in {RUN_TIMEOUT} seconds") from None
        if code != 0:
            raise CheckError(f"daily.py failed (exit {code}); the container log has the reason")

    def prune_debug(self, today: date) -> None:
        for directory in self.cache.glob("debug/*/????-??-??"):
            if directory.name < str(today - timedelta(days=KEEP_DEBUG_DAYS)):
                shutil.rmtree(directory, ignore_errors=True)

    def start_day(self, today: date) -> None:
        new_day = read_status(self.status_file).get("day") != str(today)
        self.sync(new_day)
        if new_day:
            self.prune_debug(today)
            self.update_status(day=str(today))

    def check(self, today: date, last: bool = False) -> None:
        """One scheduled check. `last` is the last one of the day."""
        self.start_day(today)
        if not self.published(today):
            self.run_daily(["--off-peak", *FIELDS])
        if self.auto_push:
            self.push()
        if last and not self.published(today) and announced(today):
            raise CheckError(f"arXiv has a listing for {today}, but there is no post for it")

    def attempt(self, action, *args) -> bool:
        """Run `action` under the lock and record how it went."""
        try:
            with self.lock():
                try:
                    action(*args)
                    self.update_status(
                        head=self.git("log", "-1", "--format=%h %s").stdout.strip(),
                        unpushed=self.count(f"{UPSTREAM}..HEAD"),
                    )
                except (CheckError, OSError, ValueError) as e:
                    self.record(str(e))
                    return False
                self.record(None)
                return True
        except CheckError as e:  # the lock is taken: the check that holds it records its own result
            log(str(e))
            return False

    def start(self) -> None:
        """Find a wrong key or a missing permission now, not at the first check."""
        self.start_day(datetime.now(CLOCK).date())
        if self.auto_push:
            self.git("push", "-q", "--dry-run", "origin", f"HEAD:{BRANCH}")

    def manual_run(self, args: list[str]) -> None:
        self.start_day(datetime.now(CLOCK).date())
        self.run_daily(args)
        if self.auto_push:
            self.push()

    def manual_push(self) -> None:
        self.start_day(datetime.now(CLOCK).date())
        self.push()

    def serve(self) -> None:
        self.attempt(self.start)
        while True:
            at = next_check(datetime.now(CLOCK))
            log(f"next check at {at:%Y-%m-%d %H:%M}")
            while (left := (at - datetime.now(CLOCK)).total_seconds()) > 0:
                self.update_status()
                time.sleep(min(left, HEARTBEAT_EVERY))
            self.attempt(self.check, at.date(), at == checks_on(at.date())[-1])


def show_status(path: Path) -> int:
    status = read_status(path)
    if not status:
        print("no status yet")
        return 1
    print(json.dumps(status, ensure_ascii=False, indent=2))
    if datetime.now(CLOCK) - datetime.fromisoformat(status["heartbeat_at"]) > STALE_AFTER:
        print("the scheduler has stopped")
        return 1
    return 1 if status.get("state") == "failing" else 0


def main(argv: list[str]) -> int:
    data = Path(os.environ.get("DATA_DIR") or "/data")
    command, args = (argv[0], argv[1:]) if argv else ("serve", [])
    if command == "status" and not args:
        return show_status(data / "status.json")
    if command not in ("serve", "run", "push") or (args and command != "run"):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        service = Service(data, os.environ)
    except ConfigError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 2
    if command == "serve":
        service.serve()
    if command == "run":
        return 0 if service.attempt(service.manual_run, args) else 1
    return 0 if service.attempt(service.manual_push) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

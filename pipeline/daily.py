#!/usr/bin/env python3
"""Run the daily arXiv update for every field and commit the result.

Runs arxiv_daily.py for each field in turn and stops at the first failure,
checks the posts with validate_md.py, then commits that day's posts together
with the data files the runs changed, in one commit. It never pushes: a push
deploys the site.

    .venv/bin/python pipeline/daily.py              # today's listings, then commit
    .venv/bin/python pipeline/daily.py --no-commit  # leave the result uncommitted
    .venv/bin/python pipeline/daily.py --off-peak   # for schedulers: do nothing in peak hours
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

PIPELINE_DIR = Path(__file__).resolve().parent
SITE_ROOT = PIPELINE_DIR.parent
DEFAULT_FIELDS = ["cs.AR", "cs.AI"]
TAGS_FILE = "data/tags.json"
TAG_LOG_FILE = "data/tag_log.jsonl"
VENUES_FILE = "data/venue_abbreviations.json"
# The repository's commit hook requires +0800 commit dates.
COMMIT_TZ = "Asia/Singapore"
# DeepSeek charges twice the off-peak price in these hours (start, end), on the
# COMMIT_TZ clock, Monday to Friday:
# https://api-docs.deepseek.com/zh-cn/quick_start/pricing
# Chinese public holidays are off-peak all day but are not known here: a run on
# such a day only waits for the next off-peak hours.
PEAK_HOURS = [(9, 12), (14, 18)]
# A run takes 5 to 15 minutes, 30 on a bad day; it must end before peak hours start.
# Below 40 minutes, so that the scheduled check at 13:20 still runs.
OFF_PEAK_MARGIN = timedelta(minutes=35)


class DailyError(Exception):
    pass


def off_peak_from(now: datetime) -> datetime | None:
    """When the next off-peak hours start if a run at `now` could reach peak hours, else None."""
    now = now.astimezone(ZoneInfo(COMMIT_TZ))
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    while day <= now + OFF_PEAK_MARGIN:
        if day.weekday() < 5:
            for start, end in PEAK_HOURS:
                if day + timedelta(hours=start) - OFF_PEAK_MARGIN < now < day + timedelta(hours=end):
                    return day + timedelta(hours=end)
        day += timedelta(days=1)
    return None


def git(repo: Path, *args: str, input: str | None = None, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), *args], input=input, capture_output=True, text=True, env=env,
    )


def git_ok(repo: Path, *args: str) -> str:
    proc = git(repo, *args)
    if proc.returncode != 0:
        raise DailyError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout


def pending_paths(repo: Path, paths: list[str]) -> list[str]:
    """The paths among `paths` that are untracked or differ from HEAD."""
    out = git_ok(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--", *paths)
    return [entry[3:] for entry in out.split("\0") if entry]


def json_at_head(repo: Path, path: str) -> dict:
    proc = git(repo, "show", f"HEAD:{path}")
    if proc.returncode != 0:
        return {}
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError:
        return {}


def new_log_events(repo: Path, path: str) -> list[dict]:
    """Events of the append-only log at `path` that HEAD does not have yet."""
    proc = git(repo, "show", f"HEAD:{path}")
    old = set(proc.stdout.splitlines()) if proc.returncode == 0 else set()
    try:
        lines = (repo / path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    events = []
    for line in lines:
        if line.strip() and line not in old:
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return events


def read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def run_field(field: str, repo: Path, date: str | None, cache_dir: str | None) -> dict:
    cmd = [
        sys.executable, str(PIPELINE_DIR / "arxiv_daily.py"), field,
        "--output", str(repo / "_posts"),
        "--tags", str(repo / TAGS_FILE),
        "--venue-abbrevs", str(repo / VENUES_FILE),
    ]
    if date:
        cmd += ["--date", date]
    if cache_dir:
        cmd += ["--cache-dir", cache_dir]
    print(f"== {field}", file=sys.stderr, flush=True)
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, text=True)
    if proc.returncode != 0:
        raise DailyError(f"{field} failed (exit {proc.returncode}), nothing committed")
    lines = proc.stdout.strip().splitlines()
    if not lines:
        raise DailyError(f"{field} printed no run summary, nothing committed")
    return json.loads(lines[-1])


def validate(posts: list[Path]) -> None:
    proc = subprocess.run([sys.executable, str(PIPELINE_DIR / "validate_md.py"), *map(str, posts)])
    if proc.returncode != 0:
        raise DailyError("validate_md.py reported errors, nothing committed")


def describe(repo: Path, summaries: list[dict]) -> list[str]:
    """One line per field, then the tag changes and venue abbreviations added since HEAD."""
    lines = []
    for s in summaries:
        if s.get("skipped"):
            lines.append(f"{s['field']}: {s['total']} papers (post from an earlier run)")
        else:
            lines.append(f"{s['field']}: {s['total']} papers, {s.get('reused_summaries', 0)} summaries reused")
    old_tags_json, current_tags_json = json_at_head(repo, TAGS_FILE), read_json(repo / TAGS_FILE)
    old_tag_list = old_tags_json.get("tags", [])
    current = current_tags_json.get("tags", [])
    old_tags, current_set = set(old_tag_list), set(current)
    new_tags = [t for t in current if t not in old_tags]
    if new_tags:
        lines.append(f"New tags: {', '.join(new_tags)}")
    current_probation = current_tags_json.get("probation") or {}
    kept = [
        t for t in old_tags_json.get("probation") or {}
        if t not in current_probation and t in current_set
    ]
    if kept:
        lines.append(f"Tags kept after probation: {', '.join(kept)}")
    dropped = [t for t in old_tag_list if t not in current_set]
    if dropped:
        lines.append(f"Tags dropped after probation: {', '.join(dropped)}")
    renames = Counter(
        (e.get("from"), e.get("to")) for e in new_log_events(repo, TAG_LOG_FILE)
        if isinstance(e, dict) and e.get("event") == "mapped"
    )
    if renames:
        lines.append("Tags mapped: " + ", ".join(f"{old} -> {new} ({n})" for (old, new), n in renames.items()))
    old_venues = json_at_head(repo, VENUES_FILE).get("full_names", {})
    added = {
        k: v for k, v in read_json(repo / VENUES_FILE).get("full_names", {}).items() if k not in old_venues
    }
    if added:
        lines.append("New venue abbreviations: " + ", ".join(
            f"{v.get('abbr')}{' (review)' if v.get('review') else ''}" for v in added.values()
        ))
    return lines


def commit_day(repo: Path, summaries: list[dict], body: list[str]) -> str | None:
    """Commit the day's posts and changed data files; None when there is nothing new."""
    posts = {str(Path(s["output_file"]).resolve().relative_to(repo)): s["listing_date"] for s in summaries}
    pending = pending_paths(repo, list(posts) + [TAGS_FILE, TAG_LOG_FILE, VENUES_FILE])
    new_posts = [p for p in posts if p in pending]
    if not new_posts:
        return None
    verb = "update" if git_ok(repo, "ls-files", "--", *new_posts).split() else "add"
    dates = sorted({posts[p] for p in new_posts})
    message = "\n".join([f"feat(posts): {verb} arXiv posts for {', '.join(dates)}", "", *body, ""])
    git_ok(repo, "add", "--", *pending)
    proc = git(repo, "commit", "-q", "-F", "-", input=message, env={**os.environ, "TZ": COMMIT_TZ})
    if proc.returncode != 0:
        raise DailyError(
            "git commit failed; the files stay staged, fix the problem and commit them by hand:\n"
            + (proc.stderr or proc.stdout).strip()
        )
    return git_ok(repo, "log", "-1", "--format=%h %s").strip()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the daily arXiv update and commit it")
    parser.add_argument("fields", nargs="*", help=f"arXiv fields in run order (default: {' '.join(DEFAULT_FIELDS)})")
    parser.add_argument("--date", help="Use saved HTML for this date (YYYY-MM-DD) instead of fetching")
    parser.add_argument("--cache-dir", help="Cache directory passed to arxiv_daily.py")
    parser.add_argument("--no-commit", action="store_true", help="Run and validate, but do not commit")
    parser.add_argument(
        "--off-peak", action="store_true",
        help="Do nothing and exit 0 when the run could reach the LLM API's peak hours",
    )
    parser.add_argument("--repo", default=str(SITE_ROOT), help="Site repository (default: %(default)s)")
    args = parser.parse_args(argv)
    repo = Path(args.repo).resolve()

    if args.off_peak and (resume := off_peak_from(datetime.now().astimezone())):
        print(f"In or close to peak hours, nothing run. Off-peak from {resume:%Y-%m-%d %H:%M}.")
        return 0

    try:
        if not args.no_commit:
            staged = git_ok(repo, "diff", "--cached", "--name-only").split()
            if staged:
                raise DailyError(
                    "the index already has staged changes (" + ", ".join(staged)
                    + "); commit or unstage them first"
                )
        summaries = [run_field(f, repo, args.date, args.cache_dir) for f in args.fields or DEFAULT_FIELDS]
        validate([Path(s["output_file"]) for s in summaries])
        body = describe(repo, summaries)
        commit = None if args.no_commit else commit_day(repo, summaries, body)
    except DailyError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    print("\n".join(body))
    if args.no_commit:
        print("Not committed (--no-commit).")
    elif commit is None:
        print("No new posts, nothing committed.")
    else:
        print(f"Committed {commit}. Not pushed; push when the site should update.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

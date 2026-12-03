#!/usr/bin/env python3
"""Generate the site-wide tag pages from the posts and data/tags.json.

Every listed tag gets a page that lists every paper carrying it on any date,
100 papers per page, newest first. A paper appears once per tag page, at the
most recent appearance that carries the tag. Runs before the Jekyll build
(the deploy workflow, tools/run.sh, tools/test.sh); the output is not
committed. Design: pipeline/docs/tag-pages.md.

    python3 pipeline/tag_pages.py    # writes tag-pages/ and _data/tag_index.json
"""

from __future__ import annotations

import argparse
import html
import json
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

from arxiv_daily import (
    DEFAULT_POSTS_DIR,
    DEFAULT_TAGS_PATH,
    SITE_ROOT,
    _OVERVIEW_PAPER_RE,
    _POST_ARXIV_ID_RE,
    _POST_NAME_RE,
    _unescape_md_inline,
)

DEFAULT_OUT_DIR = SITE_ROOT / "tag-pages"
DEFAULT_INDEX_PATH = SITE_ROOT / "_data" / "tag_index.json"
DEFAULT_CONFIG_PATH = SITE_ROOT / "_config.yml"
# Written into the output directory; a directory without it is never deleted.
MARKER_NAME = ".generated-by-tag_pages"
PER_PAGE = 100
# Must match the posts' permalink in _config.yml (tests check it).
POST_PERMALINK = "/posts/:year/:month/:day/:title/"
TAG_URL = "/tags/{slug}/"

_TAGS_PREFIX = "- **Tags**: "
_VENUE_PREFIX = "- **Venue**: "
_CODE_PREFIX = "- **Code**: "
_SUMMARY_PREFIX = "- **Summary**: "
_CROSS_SUFFIX = "(cross-listed)"
_CODE_LINK_RE = re.compile(r"\[code\]\(([^)\s]+)\)")
_BASEURL_RE = re.compile(r"""^baseurl:\s*["']?([^"'\s#]*)""", re.MULTILINE)
_SLUG_SEP_RE = re.compile(r"[^a-z0-9]+")


class TagPagesError(Exception):
    pass


@dataclass
class Appearance:
    """One paper block in one post."""

    date: str
    field: str
    num: int
    paper: str
    title: str
    tags: list[str]
    cross: bool = False
    venue: str = ""
    code: tuple[str, ...] = ()
    summary: str = ""

    @property
    def rank(self) -> tuple:
        """Larger is more recent. On one day the field's own listing beats a cross-list."""
        return (self.date, not self.cross, self.field, self.num)


@dataclass
class Row:
    """One paper on one tag page."""

    main: Appearance
    others: list[Appearance]
    other_tags: list[str]
    venue: str
    code: tuple[str, ...]


def slugify(name: str) -> str:
    return _SLUG_SEP_RE.sub("-", name.lower()).strip("-")


def read_baseurl(config_path: Path) -> str:
    m = _BASEURL_RE.search(config_path.read_text(encoding="utf-8"))
    return m.group(1).rstrip("/") if m else ""


def post_url(baseurl: str, date: str, title: str) -> str:
    year, month, day = date.split("-")
    path = (POST_PERMALINK.replace(":year", year).replace(":month", month)
            .replace(":day", day).replace(":title", title))
    return baseurl + path


def scan_appearances(posts_dir: Path) -> list[Appearance]:
    """Every paper block in the posts, in file order."""
    found: list[Appearance] = []
    for path in sorted(posts_dir.glob("*.md")):
        name = _POST_NAME_RE.match(path.name)
        if not name:
            continue
        date, field = name.groups()
        cur: Appearance | None = None
        for line in path.read_text(encoding="utf-8").splitlines() + [""]:
            if (h3 := _OVERVIEW_PAPER_RE.match(line)) or not line:
                if cur is not None and cur.paper:
                    found.append(cur)
                cur = None
                if h3:
                    title = " ".join(html.unescape(h3.group(2)).split())
                    cur = Appearance(date, field, int(h3.group(1)), "", title, [])
            elif cur is None:
                continue
            elif a := _POST_ARXIV_ID_RE.match(line):
                cur.paper = a.group(1)
                cur.cross = line.rstrip().endswith(_CROSS_SUFFIX)
            elif line.startswith(_TAGS_PREFIX):
                cur.tags = [t.strip() for t in line[len(_TAGS_PREFIX):].split(",") if t.strip()]
            elif line.startswith(_VENUE_PREFIX):
                cur.venue = line[len(_VENUE_PREFIX):].strip()
            elif line.startswith(_CODE_PREFIX):
                cur.code = tuple(_CODE_LINK_RE.findall(line))
            elif line.startswith(_SUMMARY_PREFIX):
                cur.summary = _unescape_md_inline(line[len(_SUMMARY_PREFIX):]).strip()
    return found


def build_rows(appearances: list[Appearance], listed: list[str]) -> dict[str, list[Row]]:
    """Rows of every listed tag that has papers, newest first.

    A paper belongs to a tag when any of its appearances carries the tag. Its
    row is the most recent appearance that does; the paper's other listed tags
    are the union over all its appearances.
    """
    listed_set = set(listed)
    by_paper: dict[str, list[Appearance]] = {}
    for app in appearances:
        by_paper.setdefault(app.paper, []).append(app)
    rows: dict[str, list[Row]] = {}
    for apps in by_paper.values():
        apps.sort(key=lambda a: a.rank, reverse=True)
        union = list(dict.fromkeys(t for a in apps for t in a.tags if t in listed_set))
        for tag in union:
            main = next(a for a in apps if tag in a.tags)
            rows.setdefault(tag, []).append(Row(
                main=main,
                others=[a for a in apps if a is not main],
                other_tags=[t for t in union if t != tag],
                venue=main.venue or next((a.venue for a in apps if a.venue), ""),
                code=main.code or next((a.code for a in apps if a.code), ()),
            ))
    for tag_rows in rows.values():
        tag_rows.sort(key=lambda r: (r.main.rank, r.main.paper), reverse=True)
    return rows


def _e(text: str) -> str:
    return html.escape(text, quote=True)


def render_row(row: Row, slugs: dict[str, str], baseurl: str) -> str:
    m = row.main
    anchor = lambda a: f"{post_url(baseurl, a.date, a.field)}#{a.num}"  # noqa: E731
    meta = [
        f'<span>{_e(m.date)}</span>',
        f'<span>{_e(m.field)}</span>',
        f'<a href="https://arxiv.org/abs/{_e(m.paper)}">arXiv:{_e(m.paper)}</a>',
    ]
    if row.venue:
        meta.append(f'<span>{_e(row.venue)}</span>')
    meta += [f'<a href="{_e(u)}">code</a>' for u in row.code]
    parts = [
        '<li class="tag-paper">',
        f'<a class="tag-paper-title" href="{_e(anchor(m))}">{_e(m.title)}</a>',
        f'<div class="tag-paper-meta text-muted small">{" · ".join(meta)}</div>',
    ]
    if row.other_tags:
        links = "".join(
            f'<a class="post-tag" href="{_e(baseurl + TAG_URL.format(slug=slugs[t]))}">{_e(t)}</a>'
            for t in row.other_tags
        )
        parts.append(f'<div class="tag-paper-tags">{links}</div>')
    if m.summary:
        parts.append(f'<p class="tag-paper-summary">{_e(m.summary)}</p>')
    if row.others:
        also = ", ".join(f'<a href="{_e(anchor(a))}">{_e(a.date)} {_e(a.field)}</a>' for a in row.others)
        parts.append(f'<div class="tag-paper-also text-muted small">其他收录：{also}</div>')
    parts.append("</li>")
    return "\n".join(parts)


def page_url(baseurl: str, slug: str, page: int) -> str:
    url = baseurl + TAG_URL.format(slug=slug)
    return url if page == 1 else f"{url}page{page}/"


def render_pager(baseurl: str, slug: str, page: int, total: int) -> str:
    if total <= 1:
        return ""

    def item(label: str, target: int | None, *, cls: str = "", aria: str = "") -> str:
        aria_attr = f' aria-label="{aria}"' if aria else ""
        if target is None:
            return f'<li class="page-item disabled{cls}"><span class="page-link"{aria_attr}>{label}</span></li>'
        return (f'<li class="page-item{cls}"><a class="page-link" href="{_e(page_url(baseurl, slug, target))}"'
                f"{aria_attr}>{label}</a></li>")

    shown = sorted({1, total} | {p for p in range(page - 2, page + 3) if 1 <= p <= total})
    items = [item('<i class="fas fa-angle-left"></i>', page - 1 if page > 1 else None, aria="previous-page")]
    prev = 0
    for p in shown:
        if p > prev + 1:
            items.append(item("...", None))
        items.append(item(str(p), p, cls=" active" if p == page else ""))
        prev = p
    items.append(f'<li class="page-index align-middle"><span>{page}</span>'
                 f'<span class="text-muted"> / {total}</span></li>')
    items.append(item('<i class="fas fa-angle-right"></i>', page + 1 if page < total else None, aria="next-page"))
    return ('<nav aria-label="Page Navigation">\n<ul class="pagination align-items-center mt-4 mb-0">\n'
            + "\n".join(items) + "\n</ul>\n</nav>")


def render_page(tag: str, slug: str, rows: list[Row], page: int, total: int, papers: int,
                slugs: dict[str, str], baseurl: str) -> str:
    front = {
        "layout": "tag-page",
        "title": tag,
        "permalink": page_url("", slug, page),
        "tag_papers": papers,
        "tag_page": page,
        "tag_pages": total,
        "render_with_liquid": False,
    }
    # JSON scalars are valid YAML, so names with quotes or colons stay safe.
    head = "\n".join(f"{k}: {json.dumps(v, ensure_ascii=False)}" for k, v in front.items())
    body = "\n".join(render_row(r, slugs, baseurl) for r in rows)
    pager = render_pager(baseurl, slug, page, total)
    return f"---\n{head}\n---\n<ul class=\"tag-papers ps-0\">\n{body}\n</ul>\n{pager}\n"


def check_slugs(names: list[str]) -> dict[str, str]:
    slugs: dict[str, str] = {}
    by_slug: dict[str, str] = {}
    for name in names:
        slug = slugify(name)
        if not slug:
            raise TagPagesError(f"tag {name!r} has an empty slug")
        if slug in by_slug:
            raise TagPagesError(f"tags {by_slug[slug]!r} and {name!r} share the slug {slug!r}")
        by_slug[slug] = name
        slugs[name] = slug
    return slugs


def clear_out_dir(out_dir: Path) -> None:
    if not out_dir.exists():
        return
    if not (out_dir / MARKER_NAME).exists():
        raise TagPagesError(f"{out_dir} exists but was not written by tag_pages.py; not deleting it")
    shutil.rmtree(out_dir)


def generate(posts_dir: Path, tags_path: Path, out_dir: Path, index_path: Path, config_path: Path,
             per_page: int = PER_PAGE) -> dict:
    listed = json.loads(tags_path.read_text(encoding="utf-8"))["tags"]
    slugs = check_slugs(listed)
    baseurl = read_baseurl(config_path)
    rows = build_rows(scan_appearances(posts_dir), listed)

    clear_out_dir(out_dir)
    out_dir.mkdir(parents=True)
    (out_dir / MARKER_NAME).write_text("Generated by pipeline/tag_pages.py; deleted on every run.\n", encoding="utf-8")
    index = []
    pages = 0
    for tag in listed:
        tag_rows = rows.get(tag)
        if not tag_rows:
            continue
        slug = slugs[tag]
        total = -(-len(tag_rows) // per_page)
        for page in range(1, total + 1):
            chunk = tag_rows[(page - 1) * per_page: page * per_page]
            dest = out_dir / slug / ("index.html" if page == 1 else f"page{page}/index.html")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(render_page(tag, slug, chunk, page, total, len(tag_rows), slugs, baseurl),
                            encoding="utf-8")
        pages += total
        index.append({"name": tag, "slug": slug, "papers": len(tag_rows)})
    index.sort(key=lambda t: (-t["papers"], t["name"].lower()))
    index_path.parent.mkdir(parents=True, exist_ok=True)
    index_path.write_text(json.dumps({
        "tags": index,
        "slugs": {t["name"]: t["slug"] for t in index},
    }, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return {"tags": len(index), "rows": sum(t["papers"] for t in index), "pages": pages}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--posts", type=Path, default=DEFAULT_POSTS_DIR)
    parser.add_argument("--tags", type=Path, default=DEFAULT_TAGS_PATH)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--index", type=Path, default=DEFAULT_INDEX_PATH)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    args = parser.parse_args(argv)
    try:
        stats = generate(args.posts, args.tags, args.out_dir, args.index, args.config)
    except TagPagesError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"{stats['tags']} tag pages, {stats['rows']} rows, {stats['pages']} pages -> {args.out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

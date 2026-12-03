"""Tests for tag_pages.py: the site-wide tag pages generated before the Jekyll build."""
import json
import re
from pathlib import Path

import pytest

import arxiv_daily
import tag_pages
from tag_pages import Appearance


def _block(num, pid, title, tags, *, cross=False, venue="", code=(), summary="s"):
    suffix = " (cross-listed)" if cross else ""
    lines = [
        f'<h3 id="{num}">[{num}] {title}</h3>',
        f"- **arXiv**: [{pid}](https://arxiv.org/abs/{pid}){suffix}",
        "- **Authors**: A. Author",
        "- **Subjects**: cs.AI",
    ]
    if tags:
        lines.append(f"- **Tags**: {tags}")
    if venue:
        lines.append(f"- **Venue**: {venue}")
    if code:
        lines.append("- **Code**: " + ", ".join(f"[code]({u})" for u in code))
    lines.append(f"- **Summary**: {summary}")
    return "\n".join(lines) + "\n\n"


def _post(posts: Path, name: str, blocks: list[str]):
    head = '---\ntitle: "x"\n---\n\n- **1 篇新投稿**：LLM Agent ([[1]](#1))\n\n---\n\n## 新投稿 (1)\n\n'
    (posts / name).write_text(head + "".join(blocks), encoding="utf-8")


@pytest.fixture
def site(tmp_path):
    posts = tmp_path / "_posts"
    posts.mkdir()
    (tmp_path / "_config.yml").write_text('baseurl: "/arxiv-daily"\n', encoding="utf-8")
    (tmp_path / "tags.json").write_text(json.dumps({
        "tags": ["LLM Agent", "AI Safety", "LLM Safety", "Unused Tag"],
        "probation": {"LLM Safety": "2026-11-01"},
    }), encoding="utf-8")
    _post(posts, "2026-04-09-welcome-to-arxiv-daily.md", [])
    _post(posts, "2026-04-10-cs.AI.md", [
        _block(1, "2604.00001", "Old &amp; New", "LLM Agent, AI Safety, Off List", venue="ICML 2026"),
        _block(2, "2604.00002", "Second", "Off List"),
    ])
    _post(posts, "2026-04-10-cs.AR.md", [
        _block(3, "2604.00003", "Cross", "LLM Agent", cross=True),
    ])
    _post(posts, "2026-06-05-cs.AI.md", [
        _block(7, "2604.00001", "Old and New v2", "LLM Safety, LLM Agent",
               code=("https://github.com/a/b", "https://github.com/a/c"), summary=r"x \* y \_ z"),
    ])
    _post(posts, "2026-06-05-cs.AR.md", [
        _block(4, "2604.00003", "Cross own", "LLM Agent"),
    ])
    return tmp_path


def _generate(site, per_page=tag_pages.PER_PAGE):
    return tag_pages.generate(
        site / "_posts", site / "tags.json", site / "tag-pages", site / "_data" / "tag_index.json",
        site / "_config.yml", per_page=per_page,
    )


def _front(path: Path) -> dict:
    head = path.read_text(encoding="utf-8").split("---\n")[1]
    return {k: json.loads(v) for k, v in (line.split(": ", 1) for line in head.splitlines())}


def test_post_permalink_and_baseurl_match_the_site_config():
    config = (arxiv_daily.SITE_ROOT / "_config.yml").read_text(encoding="utf-8")
    assert f"permalink: {tag_pages.POST_PERMALINK}" in config
    assert tag_pages.read_baseurl(arxiv_daily.SITE_ROOT / "_config.yml") == "/arxiv-daily"


@pytest.mark.parametrize("name, slug", [
    ("LLM Agent", "llm-agent"),
    ("Alzheimer's Disease Modeling", "alzheimer-s-disease-modeling"),
    ("C++ / CUDA", "c-cuda"),
    ("3D Gaussian Splatting", "3d-gaussian-splatting"),
])
def test_slugify(name, slug):
    assert tag_pages.slugify(name) == slug


def test_check_slugs_rejects_shared_and_empty_slugs():
    with pytest.raises(tag_pages.TagPagesError, match="share the slug"):
        tag_pages.check_slugs(["LLM Agent", "LLM-Agent"])
    with pytest.raises(tag_pages.TagPagesError, match="empty slug"):
        tag_pages.check_slugs(["+++"])


def test_scan_appearances_reads_every_field(site):
    apps = tag_pages.scan_appearances(site / "_posts")
    assert [(a.date, a.field, a.num, a.paper) for a in apps] == [
        ("2026-04-10", "cs.AI", 1, "2604.00001"),
        ("2026-04-10", "cs.AI", 2, "2604.00002"),
        ("2026-04-10", "cs.AR", 3, "2604.00003"),
        ("2026-06-05", "cs.AI", 7, "2604.00001"),
        ("2026-06-05", "cs.AR", 4, "2604.00003"),
    ]
    first, _, cross, v2, _ = apps
    assert first.title == "Old & New"
    assert first.tags == ["LLM Agent", "AI Safety", "Off List"]
    assert first.venue == "ICML 2026" and first.code == ()
    assert cross.cross and not first.cross
    assert v2.code == ("https://github.com/a/b", "https://github.com/a/c")
    assert v2.summary == "x * y _ z"


def test_rows_take_the_latest_appearance_that_carries_the_tag(site):
    rows = tag_pages.build_rows(tag_pages.scan_appearances(site / "_posts"),
                                ["LLM Agent", "AI Safety", "LLM Safety", "Unused Tag"])
    assert set(rows) == {"LLM Agent", "AI Safety", "LLM Safety"}

    # AI Safety is only on the first appearance, so its row keeps that one.
    (safety,) = rows["AI Safety"]
    assert (safety.main.date, safety.main.num, safety.main.title) == ("2026-04-10", 1, "Old & New")
    assert [(a.date, a.num) for a in safety.others] == [("2026-06-05", 7)]
    # Other tags are the union over all appearances, off-list ones left out.
    assert safety.other_tags == ["LLM Safety", "LLM Agent"]
    # Venue and code fall back to the latest appearance that has them.
    assert safety.venue == "ICML 2026"
    assert safety.code == ("https://github.com/a/b", "https://github.com/a/c")

    agent = rows["LLM Agent"]
    assert [(r.main.paper, r.main.date, r.main.field) for r in agent] == [
        ("2604.00003", "2026-06-05", "cs.AR"),
        ("2604.00001", "2026-06-05", "cs.AI"),
    ]
    assert agent[1].main.title == "Old and New v2"
    assert agent[1].other_tags == ["LLM Safety", "AI Safety"]


def test_same_day_own_listing_beats_the_cross_list():
    own = Appearance("2026-04-10", "cs.AI", 9, "p", "own", ["T"])
    cross = Appearance("2026-04-10", "cs.AR", 1, "p", "cross", ["T"], cross=True)
    (row,) = tag_pages.build_rows([cross, own], ["T"])["T"]
    assert row.main is own and row.others == [cross]


def test_generate_writes_pages_and_index(site):
    stats = _generate(site)
    assert stats == {"tags": 3, "rows": 4, "pages": 3}
    out = site / "tag-pages"
    assert sorted(p.relative_to(out).as_posix() for p in out.rglob("index.html")) == [
        "ai-safety/index.html", "llm-agent/index.html", "llm-safety/index.html",
    ]
    assert (out / tag_pages.MARKER_NAME).exists()

    front = _front(out / "llm-agent" / "index.html")
    assert front == {
        "layout": "tag-page", "title": "LLM Agent", "permalink": "/tags/llm-agent/",
        "tag_papers": 2, "tag_page": 1, "tag_pages": 1, "render_with_liquid": False,
    }
    page = (out / "ai-safety" / "index.html").read_text(encoding="utf-8")
    assert 'href="/arxiv-daily/posts/2026/04/10/cs.AI/#1">Old &amp; New</a>' in page
    assert '<a class="post-tag" href="/arxiv-daily/tags/llm-safety/">LLM Safety</a>' in page
    assert '<a href="https://arxiv.org/abs/2604.00001">arXiv:2604.00001</a>' in page
    assert "<span>ICML 2026</span>" in page
    assert '<a href="https://github.com/a/c">code</a>' in page
    assert '其他收录：<a href="/arxiv-daily/posts/2026/06/05/cs.AI/#7">2026-06-05 cs.AI</a>' in page
    assert "pagination" not in page

    index = json.loads((site / "_data" / "tag_index.json").read_text(encoding="utf-8"))
    assert index["tags"] == [
        {"name": "LLM Agent", "slug": "llm-agent", "papers": 2},
        {"name": "AI Safety", "slug": "ai-safety", "papers": 1},
        {"name": "LLM Safety", "slug": "llm-safety", "papers": 1},
    ]
    assert index["slugs"] == {"LLM Agent": "llm-agent", "AI Safety": "ai-safety", "LLM Safety": "llm-safety"}


def test_generate_paginates(site):
    _post(site / "_posts", "2026-07-01-cs.AI.md",
          [_block(n, f"2607.{n:05d}", f"P{n}", "LLM Agent") for n in range(1, 4)])
    _generate(site, per_page=2)
    out = site / "tag-pages" / "llm-agent"
    pages = [out / "index.html", out / "page2" / "index.html", out / "page3" / "index.html"]
    assert [_front(p)["permalink"] for p in pages] == ["/tags/llm-agent/", "/tags/llm-agent/page2/",
                                                      "/tags/llm-agent/page3/"]
    assert {_front(p)["tag_pages"] for p in pages} == {3}
    assert {_front(p)["tag_papers"] for p in pages} == {5}
    first, second, last = (p.read_text(encoding="utf-8") for p in pages)
    assert re.findall(r'class="tag-paper-title"[^>]*>([^<]*)<', first) == ["P3", "P2"]
    assert '<span class="page-link" aria-label="previous-page">' in first
    assert 'href="/arxiv-daily/tags/llm-agent/page2/" aria-label="next-page"' in first
    assert 'href="/arxiv-daily/tags/llm-agent/" aria-label="previous-page"' in second
    assert '<li class="page-item active"><a class="page-link" href="/arxiv-daily/tags/llm-agent/page3/">3</a>' in last
    assert '<span class="page-link" aria-label="next-page">' in last


def test_pager_shows_ellipsis_for_skipped_pages():
    pager = tag_pages.render_pager("", "t", 6, 20)
    labels = re.findall(r'class="page-link"[^>]*>([^<]*)<', pager)
    assert labels == ["", "1", "...", "4", "5", "6", "7", "8", "...", "20", ""]


def test_text_is_escaped_and_not_liquid(site):
    _post(site / "_posts", "2026-07-01-cs.AI.md", [
        _block(1, "2607.00001", "&lt;b&gt;Bold&lt;/b&gt; {{ site.title }}", "LLM Agent",
               venue='A "quoted" <venue>', summary=r"\<tag\> {% raw %} \| pipe"),
    ])
    _generate(site)
    page = (site / "tag-pages" / "llm-agent" / "index.html").read_text(encoding="utf-8")
    assert "&lt;b&gt;Bold&lt;/b&gt; {{ site.title }}</a>" in page
    assert "<span>A &quot;quoted&quot; &lt;venue&gt;</span>" in page
    assert '<p class="tag-paper-summary">&lt;tag&gt; {% raw %} | pipe</p>' in page
    assert _front(site / "tag-pages" / "llm-agent" / "index.html")["render_with_liquid"] is False


def test_generate_replaces_its_old_output(site):
    _generate(site)
    stale = site / "tag-pages" / "dropped-tag" / "index.html"
    stale.parent.mkdir()
    stale.write_text("old", encoding="utf-8")
    _generate(site)
    assert not stale.parent.exists()
    assert (site / "tag-pages" / "llm-agent" / "index.html").exists()


def test_generate_keeps_a_directory_it_did_not_write(site):
    other = site / "tag-pages"
    other.mkdir()
    (other / "keep.txt").write_text("mine", encoding="utf-8")
    with pytest.raises(tag_pages.TagPagesError, match="not written by tag_pages.py"):
        _generate(site)
    assert (other / "keep.txt").read_text(encoding="utf-8") == "mine"


def test_main_reports_errors(site, capsys):
    (site / "tags.json").write_text(json.dumps({"tags": ["A B", "a-b"]}), encoding="utf-8")
    code = tag_pages.main([
        "--posts", str(site / "_posts"), "--tags", str(site / "tags.json"),
        "--out-dir", str(site / "tag-pages"), "--index", str(site / "idx.json"),
        "--config", str(site / "_config.yml"),
    ])
    assert code == 1
    assert "share the slug" in capsys.readouterr().err

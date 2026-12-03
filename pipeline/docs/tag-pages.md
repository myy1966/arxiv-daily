# 全站 tag 页

每个已列入的 tag 有一个页面，列出所有日期里带这个 tag 的论文。2026-11-28 定下做全站论文级 tag 页（`todos/2026-11-28-pre-0910-tag-cleanup.md` §3），2026-12-02 定下以下设计。没有用 Chirpy 自带的按 post 归类的 `/tags/<name>/`，因为一篇 cs.AI post 就带 300–400 个 tag。

## 1. 规模（2026-12-02）

| 项目 | 数值 |
|---|---|
| 已列入的 tag | 1,091（其中试用期 110） |
| 论文条目 | 73,989，在 323 篇每日 posts 里 |
| 不同的 arXiv id | 56,674（13,282 个出现不止一次） |
| 论文最多的 tag | LLM Agent，6,797 篇 |
| 超过 1,000 条的 tag | 23 |
| 每个 tag 论文数中位数 | 51（试用期 tag 为 5，最多 35） |
| 所有 tag 页合计行数 | 151,666 |
| 每页 100 篇时的页数 | 约 2,200 |
| 当前 `_site` | 83 MB |

本机实测（2026-12-02，WSL，同一份 posts）：

| 项目 | 不带 tag 页 | 带 tag 页 |
|---|---|---|
| 生成 tag 页 | — | 5–10 秒，166 MB |
| `jekyll b` | 178 秒 | 195–338 秒（三次） |
| `_site` | 132 MB | 323 MB |
| htmlproofer | 58 秒 | 298–389 秒（两次），内存峰值 4.9 GB |

htmlproofer 原本带 tag 页跑了 20 分钟还没完。采样发现 html-proofer 5.2.1 每检查一个站内链接，都会在调试日志里对全部链接的 Hash 调用 `count`，耗时随链接数平方增长（带 tag 页有 78,380 个不同的站内链接）。`tools/htmlproofer.rb` 已打补丁让这个 `count` 直接返回大小，结果不变。

本机跑 htmlproofer 要设 `LANG=C.UTF-8`：这台 WSL 的 `en_US.UTF-8` 没有生成 locale，Ruby 会按 US-ASCII 读中文页面，读不了的文件被跳过，检查却显示通过。CI 的 Ubuntu 默认是 UTF-8，不受影响。

## 2. 哪些 tag、哪些论文

- `data/tags.json` 的 `tags` 里每个 tag 一个页面，试用期 tag 也有，不加标记。tag 被移出列表后，下一次建站页面就消失。
- 已列入但没有任何论文带着的 tag 不建页，也不进 tags 标签页（2026-12-02 没有这样的 tag）。
- 未列入的 tag 没有页面。fallback 复核里记为 `none` 的 10 篇论文没有已列入的 tag，所以不出现在任何 tag 页。
- 同一篇论文（同一个 arXiv id）会出现不止一次：后来的版本作为“替换投稿”出现在别的日期，或者同一天出现在 cs.AI 和 cs.AR 两篇 post 里。每次出现是单独打的 tag，各次往往不同（13,282 篇里 10,783 篇不同）。
- 归类取所有出现的并集：哪次出现带了某个 tag，论文就进那个 tag 的页面。这样从任何一篇 post 点 tag，打开的页面里都有这篇论文。统一同一篇论文的 tag 以后再考虑，见 `todos/2026-12-02-paper-tag-unification.md`。

## 3. 页面

- 网址：`/tags/<slug>/`，第 2 页起是 `/tags/<slug>/page2/`、`/tags/<slug>/page3/`……
- slug：tag 名转小写，每段非字母数字的字符换成一个 `-`，去掉首尾的 `-`。2026-12-02 的 1,091 个 tag 没有冲突；以后出现冲突时生成脚本报错。
- 每页 100 篇，按日期从新到旧。
- 每篇论文在一个 tag 页里只占一行。这一行取**带这个 tag 的最近一次出现**：标题、链接（到那篇 post 里的论文位置）、排序日期都用那次的。
- 每行显示：
  - 标题，链接到 post 里的论文位置
  - 日期、领域（cs.AI / cs.AR）、arXiv 链接、Venue、Code
  - 这篇论文的其他已列入 tag（并集，去掉当前 tag），链接到各自的 tag 页
  - 摘要，默认展开
  - 其他各次出现的日期和领域，作为小链接
- Venue 和 Code 取那次出现的；那次没有时，取有这一项的最近一次出现。
- 不显示 Authors、Subjects、Presentation。

## 4. 生成

- `pipeline/tag_pages.py` 读 `_posts/` 和 `data/tags.json`，写出：
  - `tag-pages/<slug>/index.html` 和 `tag-pages/<slug>/page<N>/index.html`：带 front matter 的页面，内容是生成好的 HTML，`render_with_liquid: false`，布局 `tag-page`。
  - `_data/tag_index.json`：每个 tag 的名字、slug、论文数，给 tags 标签页和 posts 里的链接用。
- 两者都在 `.gitignore` 里，不提交。每次生成先删掉旧的 `tag-pages/`，所以被移出列表的 tag 不会留下页面。
- 解析 posts 沿用 `tag_review.py` 和 `arxiv_daily.py` 里的正则和反转义函数，不另写一份格式。
- 部署：`.github/workflows/pages-deploy.yml` 在 `jekyll b` 之前跑 `python3 pipeline/tag_pages.py`。pipeline 只用标准库，CI 里不用装依赖。
- 本地：`tools/run.sh` 和 `tools/test.sh` 在 Jekyll 之前先跑生成脚本。
- 注意：部署 workflow 忽略 `pipeline/**` 的改动，只改生成脚本不会触发部署，要等下一次推送 posts 或手动运行 workflow。

## 5. 入口

- tags 标签页（`_tabs/tags.md`）改用自定义布局：列出全部已列入的 tag 和论文数，按论文数从多到少，带一个筛选框。
- posts 里 `- **Tags**:` 行的已列入 tag 在建站时加上链接（`_plugins/` 里的 `post_convert` 钩子），不改 posts 源文件。列表每天在变，链接写死在 posts 里的话，tag 一被移出就成了坏链。未列入的 tag 保持纯文本。
- `_config.yml` 的 jekyll-archives 只保留 categories，`/tags/` 留给 tag 页。欢迎帖的 `tags: [welcome, about]` 删掉。

## 6. 其他

- `data/` 加进 `_config.yml` 的 `exclude`，不再发布到网站。生成脚本在建站前直接读源目录，用不到发布出去的文件。

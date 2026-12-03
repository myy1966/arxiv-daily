# 统一同一篇论文的 tag（待考虑）

2026-12-02 设计 tag 页时发现。用户的意见是“后续可以考虑统一同一篇论文的 tag”，目前还没有决定做法。

## 现状（2026-12-02）

每日 post 按 arXiv 每天的公告整理。同一篇论文（同一个 arXiv id）会被收录不止一次：

- 不同日期：先以“新投稿”出现，作者每上传一个新版本，当天公告就把它列为“替换投稿”，post 又收录一次。
- 同一天两个领域：论文同时属于 cs.AI 和 cs.AR，一边是新投稿，另一边是跨领域投稿。

每次出现都是单独打的 tag，所以同一篇论文在不同次出现时的 tag 往往不一样。标题也可能随新版本改变。

| 项目 | 数值 |
|---|---|
| 不同的 arXiv id | 56,674 |
| 出现不止一次 | 13,282 |
| 其中各次 tag 不完全相同 | 10,783 |
| 只在不同日期重复 | 12,879 |
| 只在同一天两个领域重复 | 328 |
| 两种都有 | 75 |

出现次数：2 次 10,271 篇，3 次 2,216 篇，4 次 588 篇，5 次及以上 207 篇。

例：2604.07709 出现 5 次。

| 日期 | 领域 | 小节 | Tags |
|---|---|---|---|
| 04-10 | cs.AI | 新投稿 | AI Safety, Medical AI, LLM Evaluation |
| 04-14 | cs.AI | 替换投稿 | LLM Evaluation, LLM Safety, Medical AI |
| 04-16 | cs.AI | 替换投稿 | LLM Evaluation, AI Safety, Medical AI |
| 06-05 | cs.AI | 替换投稿 | LLM Safety, AI Ethics, Benchmark |
| 09-25 | cs.AI | 替换投稿 | Medical AI, Safety Evaluation |

统计方法：逐篇 post 读出每篇论文的 `- **arXiv**` 和 `- **Tags**` 行，按 arXiv id 归并后比较。

## tag 页目前的处理

tag 页（分支 `feat/tag-pages`）取所有出现的 tag 的并集：哪次出现带了某个 tag，论文就进那个 tag 的页面，每篇论文在一个 tag 页里只占一行，链接到带这个 tag 的最近一次出现。这样从任何一篇 post 点 tag，打开的页面里都有这篇论文。代价是一篇论文可能进好几个意思相近的 tag，如上例同时进 AI Safety、LLM Safety、Safety Evaluation。

统一以后，tag 页的并集规则不用改，重复会自然减少。

## 可以考虑的方向（未决定）

- 以后打 tag 时，论文再次出现就参考它以前的 tag，避免继续发散。
- 给每个 arXiv id 定一组统一的 tag，回写到它的各次出现。要定以哪次为准，或由复核决定。
- 只统一意思相近的 tag（如 AI Safety 与 LLM Safety），其余保留各次的差异。

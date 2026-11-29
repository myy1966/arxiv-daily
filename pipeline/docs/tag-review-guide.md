---
title: "列表外 tag 复核说明"
date: "2026-11-28"
---

这份说明给复核 agent 用：为一批列表外 tag 各给出一个决定。你的结论会和另一轮独立给出的建议对比，最后由站长决定。背景和整体计划见 `pipeline/docs/todos/2026-11-28-pre-0910-tag-cleanup.md`。

## 1. 背景

这个网站每天整理 arXiv 的论文，每篇论文有 1–3 个 tag，读者用它决定看不看这篇论文；网站还会有全站 tag 页，点一个 tag 看所有日期带这个 tag 的论文。tag 页只收 `data/tags.json` 里 `tags` 列表中的 tag。

"列表外 tag"是出现在 post 的 `- **Tags**:` 行里、但不在这个列表里的名字，主要来自 2026-09-10 整理之前的细分 tag、后来从列表删掉的 tag、试用期没通过的 tag。要为每个名字决定：它所在的论文以后怎么标。

## 2. 你要做什么

用户会给你一张 TSV（制表符分隔），路径形如 `pipeline/docs/todos/YYYY-MM-DD-offlist-tag-review-NN.agent.tsv`，每行一个名字。

- 为每一行填最后两列：`agent_decision` 和 `agent_reason`。
- **只改这两列**：不改其他列、不增删行、不调行的顺序，也不改仓库里的其他文件。单元格里不要有制表符和换行。
- **独立判断**：不要打开同一批次的其他文件（同名的 `.json`、`.tsv`），也不要参考其他工具或模型对这批名字的结论。
- 做完后检查：每行都填了；`map` / `alias` 的目标在 `data/tags.json` 的 `tags` 里，拼写完全一致。然后交回给用户。

## 3. 输入的列

| 列 | 含义 |
|---|---|
| `tag` | 列表外的名字 |
| `uses` | 所有 post 里的使用次数 |
| `cs_ai` / `cs_ar` | 其中 cs.AI、cs.AR 的次数 |
| `first_used` / `last_used` | 第一次和最近一次使用的 post 日期 |
| `prior` | 站长以前对这个名字的决定，没有就是空的 |
| `example_1` ~ `example_3` | 用到它的论文：post 日期、领域、arXiv 编号、标题，以及这篇论文的其他 tag |

决定作用于这个名字的**所有**论文，不是单篇。例子只有 3 篇，用得多的名字可以多看几篇：

```
grep -n "^- \*\*Tags\*\*:.*<名字>" _posts/*.md
```

标题不够判断时读摘要：post 文件是 `_posts/<日期>-<领域>.md`，按 arXiv 编号找到那篇论文，看它的 `- **Summary**:` 行。

## 4. 决定的取值

`agent_decision` 只能是下面五种之一：

| 取值 | 含义 |
|---|---|
| `map:<tag>` | 这些论文改用列表里的 `<tag>` |
| `alias:<tag>` | 同 `map`，而且以后模型再输出这个名字也自动改成 `<tag>` |
| `add` | 把这个名字加进列表（进入试用期），论文不变 |
| `drop` | 从这些论文上删掉这个名字 |
| `keep` | 不动，这些论文不会因为它出现在任何 tag 页上 |

- `map`：细分方向，或相近的方向，列表里有一个 tag 能**准确**描述这些论文。最常用。模型以后再造出这个名字，会照常进试用期。
- `alias`：**只给真正的同义词**：缩写和全称（BIM → Building Information Modeling）、换个说法的同一概念（Confidence Calibration → Model Calibration）。细分方向一律用 `map`，因为它以后可能长成独立的方向，`alias` 会挡住它。
- `add`：列表里确实缺这个方向：方向明确、会反复出现，用得多（一般 10 次以上），列表里又没有能准确描述它的 tag。新 tag 会进每天的 prompt，要谨慎。
- `drop`：名字太宽泛或没有信息量，硬并到一个具体 tag 会不对，例如 Computer Vision、Deep Learning、Machine Learning、Efficiency；而且例子论文的其他 tag 已经覆盖了主题。论文删掉它之后如果没有列表内的 tag，会另外重新打 tag，这一点不用你处理。
- `keep`：以上都不合适时才用。

## 5. 怎么判断

这些准则来自站长以前的复核：

1. **选列表里最具体、最贴切的 tag**，不要并到大类。站长多次把建议的大类改成更具体的已有 tag，例如 LLM Unlearning 改并到 Machine Unlearning（而不是 LLM Alignment），LLM Pruning 改并到 Pruning。
2. **目标必须准确描述这些论文**，只是相关不够。找不到合适的目标时：用得多、方向明确的考虑 `add`；其他 tag 已经覆盖的考虑 `drop`；都不行才 `keep`。
3. **cs.AR（硬件、体系结构）从宽**：cs.AR 每天的论文只有 cs.AI 的约 1/25，它的方向复用得慢，不要轻易把 cs.AR 的细分方向并进大类。
4. **`prior` 是站长的决定**，没有明显反例时照它的意思来。例如剪枝时的 notes 写了"可用 X / Y"，就从 X、Y 里选最贴切的。
5. **先读过去的复核表**，体会站长的取舍：
   - `pipeline/docs/todos/2026-11-27-tag-merge-review.tsv`：`old` 被合并进 `merged_into` 的复核。`decision` 是站长的决定：`keep` 是合并成立，`revert` 是两个名字分开，`retarget:<tag>` 是改并到别的 tag。`suggestion` 和 `note` 是当时给站长的建议和理由，不代表站长的看法。
   - `pipeline/docs/todos/2026-11-28-tag-prune-review.tsv`：从列表删除不常用 tag 的复核。`decision`（`remove` / `keep`）和 `notes` 都是站长写的。

## 6. `agent_reason`

用中文写一句话：为什么选这个目标，或者为什么不并。拿不准时写"不确定"和原因，站长会优先看这些行。

---
title: "列表外 tag 复核说明"
date: "2026-11-28"
---

这份说明给复核 agent 用：为一批列表外 tag 各给出一个决定。你的结论会和另一轮独立给出的建议对比，最后由站长决定。背景和整体计划见 `pipeline/docs/todos/2026-11-28-pre-0910-tag-cleanup.md`。

第 4、5 节（名字一级的取值和判断准则）、第 8 节（逐篇分流）、第 10 节（mapping 整理）和第 12 节（兜底）也会原样放进另一轮模型的 prompt，两轮按同一套标准判断。修改这几节会同时影响两轮。

## 1. 背景

这个网站每天整理 arXiv 的论文，每篇论文有 1–3 个 tag，读者用它决定看不看这篇论文；网站还会有全站 tag 页，点一个 tag 看所有日期带这个 tag 的论文。tag 页只收 `data/tags.json` 里 `tags` 列表中的 tag。

"列表外 tag"是出现在 post 的 `- **Tags**:` 行里、但不在这个列表里的名字，主要来自 2026-09-10 整理之前的细分 tag、后来从列表删掉的 tag、试用期没通过的 tag。要为每个名字决定：它所在的论文以后怎么标。

## 2. 你要做什么

用户会给你一张 TSV（制表符分隔），路径形如 `pipeline/docs/todos/YYYY-MM-DD-offlist-tag-review-NN.agent.tsv`，每行一个名字。

- 为每一行填最后两列：`agent_decision` 和 `agent_reason`。
- **只改这两列**：不改其他列、不增删行、不调行的顺序，也不改仓库里的其他文件。单元格里不要有制表符和换行。
- **独立判断**：不要打开同一批次的其他文件（同名的 `.json`、`.tsv`），也不要参考其他工具或模型对这批名字的结论。
- 做完后检查：每行都填了；取值符合第 4 节的格式，每个目标都在 `data/tags.json` 的 `tags` 里。然后交回给用户。

## 3. 输入的列

| 列 | 含义 |
|---|---|
| `tag` | 列表外的名字 |
| `uses` | 所有 post 里的使用次数 |
| `paper_count` | 用到它的论文篇数。同一篇论文可能出现在几个 post 里，这时它比 `uses` 小 |
| `cs_ai` / `cs_ar` | 其中 cs.AI、cs.AR 的次数 |
| `first_used` / `last_used` | 第一次和最近一次使用的 post 日期 |
| `prior` | 站长以前对这个名字的决定，没有就是空的 |
| `example_1` ~ `example_3` | 用到它的论文：post 日期、领域、arXiv 编号、标题，以及这篇论文的其他 tag |

## 4. 决定的取值

决定作用于这个名字的**所有**论文，只能是下面几种之一：

| 取值 | 含义 |
|---|---|
| `map:<tag>` | 这些论文改用列表里的 `<tag>` |
| `map:<tag1> + <tag2>` | 每篇论文同时改用这几个 tag（AND） |
| `alias:<tag>` | 同 `map:<tag>`，而且以后模型再输出这个名字也自动改成 `<tag>` |
| `split:<tag1> \| <tag2> \| ...` | 逐篇判断：每篇论文从这几个候选里选最贴切的（OR） |
| `add` | 把这个名字加进列表（不进试用期），论文不变 |
| `drop` | 从这些论文上删掉这个名字 |
| `keep` | 不动，这些论文不会因为它出现在任何 tag 页上 |

格式：

- 目标都必须在 `data/tags.json` 的 `tags` 里。大小写、单复数不一致没关系，会统一成列表里的写法。同一批里还不在列表里的名字不能当目标，即使你认为它应该 `add`；需要时在理由里写明，由站长最后决定。
- `map` 的多个目标用 ` + ` 分隔，`split` 的候选用 ` | ` 分隔，都至少两个；目标的顺序无所谓，会统一排序。
- `alias` 只能有一个目标。
- 不能在同一个决定里混用 `+` 和 `|`。

各取值的用法：

- `map:<tag>`：细分方向，或相近的方向，列表里有一个 tag 能**准确**描述这些论文。最常用。模型以后再造出这个名字，会照常进试用期。
- `map:<tag1> + <tag2>`（AND）：这个名字是复合概念，单个 tag 只能描述一半，而且**每一篇**论文都同时属于这几个方向。例如 Tool-Augmented Agent → `map:LLM Agent + Tool Learning`，Personalized Federated Learning → `map:Federated Learning + Personalization`，Multi-Agent Path Finding → `map:Multi-Agent System + Path Planning`。目标一般两个，最多三个。论文已有的 tag 会保留，和新目标去重，所以有的论文会变成 4 个 tag，这是允许的。只改写历史 post，以后模型再输出这个名字不会自动展开。
- `alias:<tag>`：**只给真正的同义词**：缩写和全称（BIM → Building Information Modeling）、换个说法的同一概念（Confidence Calibration → Model Calibration）。细分方向一律用 `map`，因为它以后可能长成独立的方向，`alias` 会挡住它。
- `split:<tag1> | <tag2> | ...`（OR）：这个名字一词多义，或者横跨几个不相容的子方向，不同的论文落在不同的 tag 上，而且可能的落点能列举出来。例如 Attribution → `split:Data Attribution | Feature Attribution | Authorship Attribution | Credit Assignment`，Change Detection → `split:Remote Sensing | Anomaly Detection | Image Segmentation`，Social Network Analysis → `split:Social Media Analysis | Social Simulation | Graph Learning`，Spatiotemporal Reasoning → `split:Spatial Reasoning | Temporal Reasoning | Spatiotemporal Forecasting`。候选一般 2–5 个，要覆盖这些论文的主要落点。只有一篇论文的名字不能 `split`：名字一级的决定就是这篇论文的决定，直接选 `map`、AND、`drop` 或 `keep`。看论文篇数，不看使用次数：同一篇论文出现在几个 post 里，仍然只算一篇。执行时逐篇读标题、摘要和已有 tag，在候选里选一个或几个；某篇哪个候选都不合适时，只删掉这个名字。
- `add`：学界认可的独立方向，用得多（一般 10 次以上：10 次以下的名字，在列表里时平均每 21 个更新日用不到 3 次，达不到新 tag 的试用期标准；次数只用来排除少见的名字，主要看前后两个条件），列表里又没有能准确描述它的 tag。列表里最接近的 tag 只覆盖它的一部分、或者换了视角，也算没有，例如 Token Reduction 之于 Token Pruning / Token Compression，Certified Robustness 之于 Certified Defense，EEG Decoding 之于 EEG Analysis，Trust Calibration（人机信任校准）之于 Trustworthy AI。和列表里同类的 tag 并列的名字也加，例如 Graph Foundation Model 之于 Vision Foundation Model、Earth Foundation Model。本身就是成形方向的复合名字用 `add`，不用 AND，例如 Audio Deepfake Detection、Graph Foundation Model。加进去的 tag 不经试用期，直接留在列表里、进每天的 prompt。
- `drop`：名字太宽泛或没有信息量，硬并到具体的 tag 会不对，例如 Computer Vision、Deep Learning、Machine Learning、Efficiency、Verification；而且论文的其他 tag 已经覆盖了主题。论文删掉它之后如果没有列表内的 tag，会另外重新打 tag，判断时不用考虑这一点。
- `keep`：以上都不合适时才用。

## 5. 怎么判断

这些准则来自站长以前的复核：

1. **选列表里最具体、最贴切的 tag**，不要并到大类。站长多次把建议的大类改成更具体的已有 tag，例如 LLM Unlearning 改并到 Machine Unlearning（而不是 LLM Alignment），LLM Pruning 改并到 Pruning。
2. **目标必须准确描述这些论文**，只是相关不够。找不到合适的目标时：用得多、方向明确的考虑 `add`；其他 tag 已经覆盖的考虑 `drop`；都不行才 `keep`。
3. **单个 `map`、AND 和 `split` 的界限**：
   - **按全部论文的比例判断**，不只看几篇例子：少数一方占到三分之一以上，才用 `split`；不到的话，`map` 到多数一方，不要为了少数例外改用 `split`。例如 Self-Awareness 的 26 篇里约 15 篇是 LLM 元认知、10 篇是涌现的自我概念，`split:Consciousness Emergence | Metacognition`；Self-Evolution 的 18 篇里 11 篇是自进化智能体、7 篇是模型自进化训练，`split:Self-Evolving Agent | Self-Improvement`。
   - 每篇论文都同时属于几个方向，才用 AND；只有一部分论文属于某个方向，那是 `split`，不是 AND。
4. **`split` 和 `drop` 的界限**：没有信息量的泛词用 `drop`，即使它的论文分属很多方向。有明确的主题、只是各篇落点不同、而且落点能列举，才用 `split`。落点太散、列不出几个候选的，看论文的其他 tag 是否已覆盖：覆盖了就 `drop`，否则 `keep`。
5. **cs.AR（硬件、体系结构）从宽**：cs.AR 每天的论文只有 cs.AI 的约 1/25，它的方向复用得慢，不要轻易把 cs.AR 的细分方向并进大类。
6. **站长以前的决定照着来**：`prior` 或"site owner's earlier decision"给出了站长的决定，没有明显反例时照它的意思来。剪枝时的 notes 写了"可用 X / Y"时，看这些论文：大多落在同一个上就 `map` 到它，各篇落点不同就 `split` 到这几个，每篇都同时属于几个就 AND。

## 6. 参考资料

- **过去的复核表**，先读一遍，体会站长的取舍：
  - `pipeline/docs/todos/2026-11-27-tag-merge-review.tsv`：`old` 被合并进 `merged_into` 的复核。`decision` 是站长的决定：`keep` 是合并成立，`revert` 是两个名字分开，`retarget:<tag>` 是改并到别的 tag。`suggestion` 和 `note` 是当时给站长的建议和理由，不代表站长的看法。
  - `pipeline/docs/todos/2026-11-28-tag-prune-review.tsv`：从列表删除不常用 tag 的复核。`decision`（`remove` / `keep`）和 `notes` 都是站长写的。
- **更多论文**：例子只有 3 篇，用得多的名字可以多看几篇，判断 `map`、AND、`split` 时尤其需要：

  ```
  grep -n "^- \*\*Tags\*\*:.*<名字>" _posts/*.md
  ```

- **摘要**：标题不够判断时，打开 `_posts/<日期>-<领域>.md`，按 arXiv 编号找到那篇论文，看它的 `- **Summary**:` 行。

## 7. `agent_reason`

用中文写一句话：为什么选这个目标，或者为什么不并；`split` 说明各篇大致落在哪几类。拿不准时写"不确定"和原因，站长会优先看这些行。

## 8. 逐篇分流：取值和判断

名字一级决定为 `split` 的名字，候选已经过三轮复核定下来。逐篇表的每一行是一篇带这个名字的论文，要决定这个名字在**这篇论文**上换成什么：

| 取值 | 含义 |
|---|---|
| `<tag>` | 换成这个候选 |
| `<tag1> + <tag2>` | 这篇论文同时属于这几个候选的方向 |
| `drop` | 哪个候选都不准确，只删掉这个名字 |

- 只能选这一行 `candidates` 里的 tag，不能选候选以外的 tag：候选是复核定下来的，逐篇换别的 tag 等于绕过复核。大小写、单复数不一致没关系；几个候选的顺序无所谓，会统一排序。
- 读标题和摘要，看这个名字在这篇论文里指的是哪个方向，选最贴切的候选。一般只选一个；论文确实同时属于两个方向才组合。
- 论文已有的 tag 里已经有某个候选时，照样可以选它，不会重复加。
- 哪个候选都不准确时选 `drop`，不要勉强选一个。删掉之后论文如果没有列表内的 tag，会另外重新打 tag，判断时不用考虑这一点。
- 同一个名字有很多篇都选不出合适的候选时，在理由里写明"候选不合适"，站长会回到名字一级重新决定。

## 9. 逐篇分流：你要做什么

用户会给你一张逐篇表，路径形如 `pipeline/docs/todos/YYYY-MM-DD-offlist-tag-review-NN-split.agent.tsv`，每行一篇论文：

| 列 | 含义 |
|---|---|
| `tag` | 要分流的名字 |
| `candidates` | 它的候选，用 ` \| ` 分隔 |
| `paper` | arXiv 编号 |
| `posts` | 这篇论文出现的 post（同一篇论文可能出现在几个 post 里，按同一个选择改） |
| `title` / `summary` | 标题和摘要 |
| `other_tags` | 这篇论文的其他 tag |

- 为每一行填 `agent_choice`（第 8 节的取值）和 `agent_reason`（中文一句话：这篇论文讲什么、为什么这样选）。
- 和第 2 节一样：只改这两列，不改其他列和行的顺序；独立判断，不打开同一批次的其他文件。
- 做完后检查：每行都填了，选的都是这一行的候选。然后交回给用户。

## 10. mapping 整理：`alias` 还是 `map`

每一行是 2026-11-27 ~ 28 复核过的一条合并：带旧名的论文已经改写成目标，这一点不变。现在只决定**以后模型再输出这个旧名时**，要不要自动改成目标：

| 取值 | 含义 |
|---|---|
| `alias` | 留在 `tag_mapping.json` 里：模型以后输出旧名，直接改成目标 |
| `map` | 从 `tag_mapping.json` 里删掉：模型以后输出旧名，当作新 tag 进试用期 |

- `alias` **只给真正的同义词**：缩写和全称（BIM → Building Information Modeling）、换个说法的同一概念（Confidence Calibration → Model Calibration）、去掉修饰后范围不变的名字。
- `map`：旧名是目标下的细分方向、子任务或应用场景，或者在这个网站上有可能成为一个独立的方向。"细分方向并入大类"（family）的合并基本都是 `map`。`alias` 会让它再也进不了列表；`map` 则让它走试用期，通过后还有一次重复检查。
- 目标不在 `data/tags.json` 里（`target_listed` 为 `no`）时只能 `map`。
- **拿不准时选 `map`**：定错成 `map`，代价是一个同义词偶尔进一次试用期、之后被重复检查发现；定错成 `alias`，这个方向就被悄悄挡住了。
- `model_outputs_since_0910` 是 09-10 以来模型输出这个旧名的次数，多数是 0。它只说明这条 mapping 现在很少起作用，不决定是不是同义词。
- `prior` 是站长当时的合并决定：`keep` 是同意合并，`retarget:X` 是改并到 X。这说明历史论文用目标来描述是对的，不等于两个名字是同义词。

## 11. mapping 整理：你要做什么

用户会给你一张表，路径形如 `pipeline/docs/todos/YYYY-MM-DD-mapping-review.agent.tsv`，每行一条合并：

| 列 | 含义 |
|---|---|
| `old` / `target` | 旧名和它被合并到的目标 |
| `target_listed` | 目标现在是否在 `data/tags.json` 里 |
| `merged_as` | 当时怎么合并的：family（细分方向并入大类）、prefix（去掉名字里的修饰）、review（复核时改并到这里） |
| `prior` | 站长当时的决定 |
| `model_outputs_since_0910` | 09-10 以来模型输出旧名的次数 |

- 为每一行填 `agent_decision`（`alias` 或 `map`）和 `agent_reason`（中文一句话）。
- 和第 2 节一样：只改这两列，不改其他列和行的顺序；独立判断，不打开同一批次的其他文件。
- 拿不准两个名字的范围时，可以用第 6 节的 grep 看目标 tag 现在标在哪些论文上。

## 12. 兜底：给没有列表内 tag 的论文补 tag

每一行是一篇现在没有列表内 tag 的论文。它现有的 tag 要么是复核时决定保留（`keep`）的列表外名字，要么是定为 `drop`、但删掉后论文就没有列表内 tag 而没执行的，要么是还没有决定的（例如试用期没通过的 tag）。这一步只给论文**加**列表内 tag，现有 tag 不动，没执行的 `drop` 之后会删掉：

| 取值 | 含义 |
|---|---|
| `<tag>` | 加上列表里的这个 tag |
| `<tag1> + <tag2>` | 加上这两个：论文确实同时属于两个方向 |
| `none` | 列表里没有贴切的 tag，不加 |

- 只能选 `data/tags.json` 里 `tags` 列表中的 tag，不能造新 tag。大小写、单复数不一致没关系；两个 tag 的顺序无所谓。
- 判断标准和每天给新论文打 tag 时一样：tag 是给读者决定看不看这篇论文用的，不是论文的关键词；列表里有真正贴切的 tag 就用它，**不要把关系不大的 tag 硬套上去**。
- 先看摘要讲的研究问题，再看 arXiv 分类（`subjects`）。交叉投到 cs.AI 的纯数学、物理、语言学论文，列表里的 AI 方向 tag 多半描述不了它。Mathematical Reasoning、Automated Theorem Proving 讲的是用 AI 做数学，只有论文确实在做这件事时才适用；AI for Science 讲的是用 AI 做科学研究，不是任何科学论文都能用。
- 一般选一个；论文确实同时属于两个方向才选两个，最多两个。
- 列表里没有贴切的就选 `none`。`none` 的论文不会出现在任何 tag 页上，但这比挂一个误导读者的 tag 好。
- 现有 tag 里的列表外名字（例如 Group Theory）说明了论文的主题，可以参考，但它不在列表里，不能选。

## 13. 兜底：你要做什么

用户会给你一张表，路径形如 `pipeline/docs/todos/YYYY-MM-DD-fallback-review.agent.tsv`，每行一篇论文：

| 列 | 含义 |
|---|---|
| `paper` | arXiv 编号 |
| `posts` | 这篇论文出现的 post（同一篇论文可能出现在几个 post 里，按同一个选择加） |
| `title` | 标题 |
| `subjects` | arXiv 分类，第一个是主分类 |
| `tags` | 现有 tag 和各自的状态：`keep`（复核决定保留）、`drop 未执行`、`未决定`；几个 post 里的 tag 不同时分 post 列出 |
| `abstract` / `comments` | 原文摘要和 comments |

- 为每一行填 `agent_choice`（第 12 节的取值）和 `agent_reason`（中文一句话：这篇论文讲什么、为什么选这个 tag，或为什么 `none`）。
- 和第 2 节一样：只改这两列，不改其他列和行的顺序；独立判断，不打开同一批次的其他文件。
- 拿不准某个列表内 tag 的范围时，可以用第 6 节的 grep 看它现在标在哪些论文上。
- 做完后检查：每行都填了，选的 tag 都在 `data/tags.json` 的 `tags` 里。然后交回给用户。

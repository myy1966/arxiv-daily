---
title: "post 里列表外 tag 的清理"
date: "2026-11-28"
status: "BACKLOG"
---

## 1. 背景

2026-09-10 的 tag 整理把 prompt 的 tag 列表从 3,903 个缩到 693 个。之后的 post 用的基本都是列表里的 tag，但 09-10 之前的 post 还留着大量细分 tag。2026-11-27 ~ 28 的清理只统一了写法、处理了 117 条语义合并，没有动这些"列表外"的 tag，即出现在 post 的 `- **Tags**:` 行里、但不在 `data/tags.json` 里的名字（按 `tag_dedupe_key` 比较）。

2026-11-28 决定做全站 tag 页（点一个 tag 看所有日期的论文），并且彻底清理列表外的 tag：不只是 09-10 之前的，也包括之后的和以后试用期淘汰的。

## 2. 现状（2026-11-28，tag 列表 860 个）

| | 论文 | 不同 tag | 不在列表里的 tag | 占全部使用 | 带列表外 tag 的论文 | 只有列表外 tag 的论文 |
|---|---:|---:|---:|---:|---:|---:|
| 09-10 之前 | 44,634 | 4,025 | 3,236 | 10%（12,679 / 124,767） | 25%（11,030） | 1%（371） |
| 09-10 之后 | 27,157 | 974 | 124 | 1%（281 / 54,353） | 1% | 6 篇 |

两个时期合计 3,288 个列表外的名字（72 个两边都有），12,960 次使用。

09-10 之前的 3,236 个按使用次数分：

| 使用次数 | tag 数 | 占列表外使用 |
|---|---:|---:|
| 20 次以上 | 35 | 8% |
| 5–19 次 | 818 | 60% |
| 2–4 次 | 995 | 21% |
| 1 次 | 1,388 | 11% |

用得最多的：Computer Vision（104）、Image Synthesis（55）、Social Network Analysis（51）、Jailbreak Detection（50）、Deep Learning（40）、Variational Inference（39）、Temporal Learning（37）。

要点：

- 旧论文大多有 3 个 tag（34,641 篇），2 个的 9,009 篇。列表外的通常是更细的那个，同一篇论文的其他 tag 多半在列表里。
- 只有列表外 tag 的 371 篇旧论文里，279 篇至少有一个用过 5 次以上的列表外 tag，92 篇只有长尾 tag（如 Sheaf Cohomology、Online Fair Division、ML Competition）。
- 09-10 之后的 124 个：115 个是 11-28 剪枝删掉的；9 个各用过 1 次，是模型打在论文上却没写进 `new_tags` 的（如 2026-10-26 的 Machine Learning），已在 5dd459d 修复。67858ae 又修了被拒绝批次的新 tag、声明了却没打在论文上的新 tag 进列表的问题。所以以后列表外 tag 只有两个来源：试用期没通过的和手动删掉的。
- 有 138 个名字之前已经有过决定：121 个是 11-28 剪枝从列表删掉的（1,371 次使用，`2026-11-28-tag-prune-review.tsv` 的 notes 里写了替代 tag）；17 个是 11-27 合并复核里 revert 的（68 次使用，当时决定历史 post 保留原名）。
- `data/tag_mapping.json` 的 `mapping` 有 4,209 条，真正改名的只有 99 条：3,408 条 identity 和 702 条 canonical 都指向自己；8 条写法统一里 7 条已由 `tag_dedupe_key` 覆盖（如 CyberSecurity → Cybersecurity），只有 BIM → Building Information Modeling 不是；91 条语义合并。09-10 以来 53 个更新日里，模型只输出过其中 90 条的旧名 9 次（从 debug 记录还原，另一条 Confidence Calibration 11-28 才并入）。

## 3. 决定（2026-11-28）

- **全站 tag 页，论文级**：每个 tag 一页，列出所有日期带这个 tag 的论文，只收 `data/tags.json` 里的 tag。Chirpy 和 jekyll-archives 自带的 `/tags/:name/` 是 post 级的，而一个 cs.AI post 有三四百个不同的 tag，常见 tag 的页面会列出几乎所有日期，所以不用它。tag 页本身的实现另外做。
- **3,288 个名字都复核**，长尾也不例外。只隐藏长尾的话，92 篇旧论文不会出现在任何 tag 页上，3,764 篇带长尾 tag 的论文少一个入口。
- **不整批重新打 tag**：它会连列表里的 tag 一起换掉。只对清理完仍没有列表内 tag 的论文重新打 tag（第 5 节第 8 步）。
- **三轮复核，每轮用不同的工具**：模型那一轮给建议；前期复核由你用另一个 agent 工具来做；最后由你决定。模型那一轮前两批用 pipeline 的模型；它和最终决定的一致率只有约三成，冲突时几乎从不被采纳，从第 3 批起改由第三个 agent 工具来做（2026-11-30 决定），和复核 agent 不是同一个工具。写脚本、跑第 1 轮、合并结果和执行改写的那个 agent 工具不参与复核，也不用它的子 agent 复核，免得同一个工具自产自审，留下同样的盲区。
- **改写历史和运行时的 mapping 分开**：`map` 只改写历史，只有同义词（`alias`）写进 `mapping`。09-10 之后模型重新造出了 163 个当时被排除在列表外的旧名字（865 次使用），其中 120 个（771 次）已经回到列表，如 Steganography、Homomorphic Encryption、Quantum Chemistry、Voice Agent。把这些名字写进 `mapping` 会悄悄挡住这类回归。
- **通过试用期的 tag 做重复检查**（第 7 节）。
- **mapping 先保留**，只留同义词；按运行情况再决定是否整个删掉（第 8 节）。
- **一个名字可以对应多个目标**（2026-11-29 试点前补充）：复合概念同时改成几个 tag（AND），一词多义的逐篇从候选里选（`split`，OR）。只有一个 `map` 目标时，这两类名字要么丢信息，要么对一部分论文不准。
- **tag 数据按读写方分成 4 个文件**（第 4 节末）。每天的运行不写 `tag_mapping.json`；试用期结果和 mapping 命中明确记进仓库，不靠本机日志和 debug 记录。

## 4. 每个名字的决定

| 取值 | post | `tag_mapping.json` | `tags.json` |
|---|---|---|---|
| `map:<tag>` | 改成 `<tag>` | 不写 | 不变 |
| `map:<tag1> + <tag2>` | 改成这几个 tag（AND） | 不写 | 不变 |
| `alias:<tag>` | 改成 `<tag>` | 加一条 `old → <tag>` | 不变 |
| `split:<tag1> \| <tag2>` | 逐篇改成候选里的一个或几个，或删掉（OR） | 不写 | 不变 |
| `add` | 不变 | 不写 | 加入，不进试用期 |
| `drop` | 从这篇论文删掉 | 不写 | 不变 |
| `keep` | 不变，没有 tag 页 | 不写 | 不变 |

取值的格式、各自的适用场景和判断标准写在复核说明 `pipeline/docs/tag-review-guide.md` 的第 4、5 节，模型那一轮的 prompt 原样使用这两节。格式要点：目标都必须在 `data/tags.json` 里；AND 用 ` + `、`split` 用 ` | ` 分隔，都至少两个目标；`alias` 只能一个目标。`tag_review.py` 把目标统一成列表里的写法、去重并排序，所以两轮只是目标顺序不同时算一致。列表里的 tag 不能含 `+` 或 `|`，脚本会检查。

两轮复核只能选已经在列表里的 tag。你最后填的 `decision` 可以多一种目标：同一批里你定为 `add` 的名字（2026-11-29 决定），例如 Computational Social Science 定为 `add` 后，Social Science 可以 `map` 到它。执行时先加、再映射；被依赖的名字最后不是 `add` 时，执行前列出依赖它的决定，让你改。

- `map`：细分方向并到列表里相近或更大的 tag。按 tag 名映射，同一个名字在所有论文里改成同一个目标，目标必须在 `data/tags.json` 里。模型以后再造出这个名字，照常进试用期；它回到列表时，第 7 节的恢复检查会建议把改写过的论文改回来。
- `map:<tag1> + <tag2>`（AND）：复合概念，每篇论文都同时属于这几个方向，如 Tool-Augmented Agent → LLM Agent + Tool Learning、Personalized Federated Learning → Federated Learning + Personalization。旧名在论文 tag 里的位置换成这几个目标，和论文已有的 tag 去重。旧论文原来有 2–3 个 tag，展开后可能变成 4 个：允许，不截掉原有的 tag，每天新论文的 prompt 仍是 1–2 个 tag。AND 不写进 `mapping`：模型以后再输出这个名字，照常进试用期。
- `alias`：只用于同义词和缩写，如 BIM → Building Information Modeling、Confidence Calibration → Model Calibration。这种名字再造出来只会和列表里的 tag 重复，所以日常运行时直接改成目标。
- `split:<tag1> | <tag2> | ...`（OR）：一词多义或横跨几个不相容的子方向，各篇落点不同、候选能列举，如 Attribution → Data Attribution / Feature Attribution / Authorship Attribution / Credit Assignment。决定时只定候选；执行时逐篇选（第 5 节第 7 步）。和 `drop` 的界限：Computer Vision、Deep Learning、Verification 这类没有信息量的泛词仍是 `drop`。
- `add`：列表里确实缺这个方向，例如用得多、又没有合适的列表 tag 可以并过去。直接加进列表，不进试用期（2026-11-29 决定）：试用期只算加入后的新使用，这些名字 09-10 之后基本不在列表里、也就没再被用过，未必能在 21 个更新日里用满 3 次；没通过就会离开列表，连同映射到它的论文一起又成了列表外 tag，等于撤回了这次复核。试用期是筛模型自己造的 tag 的，复核加的 tag 已经过三轮判断。先例是 11-28 合并复核加回的 7 个 tag（LLM-as-a-Judge、Code Review 等），也没进试用期。以后用得太少，可以在剪枝复核里删，同时决定历史 post 怎么改。
- `drop`：名字太宽泛或没有信息量，硬并到一个具体 tag 会不对（如 Computer Vision、Deep Learning），而论文的其他 tag 已经覆盖了。只在论文还剩列表内 tag 时生效；否则这篇论文进第 5 节第 8 步重新打 tag。不写进 `mapping`：写成空字符串会让日常运行时把模型输出的同名 tag 静默删掉。
- `keep`：尽量少用，完成时单独列出数量。

### 数据文件

清理后 `data/` 下和 tag 相关的文件是 4 个，每个只管一件事：

| 文件 | 作用 | 谁写 | 谁读 |
|---|---|---|---|
| `tags.json` | tag 列表、试用期 | 每天的运行、复核 | 每天的运行 |
| `tag_mapping.json` | 同义词 → 列表里的 tag | 复核 | 每天的运行 |
| `tag_decisions.json` | 列表外名字的决定、复核批次 | 复核 | 复核脚本 |
| `tag_log.jsonl` | 改写、试用期结果、mapping 命中 | 复核、每天的运行 | 复核脚本 |

- `tags.json`：不变。
- `tag_mapping.json`：只有 `mapping`，放决定为 `alias` 的名字和 BIM，几十条。执行复核时由 `tag_decisions.json` 里的 `alias` 决定生成，脚本检查两边一致。每天的运行只读它、不写它，它的每次修改都对应一次复核。原来的 `canonical`、`aliases`、`identity`、`reason` 删掉，`review` 移到 `tag_decisions.json`。
- `tag_decisions.json`：每个列表外名字的决定（规范化后的取值，如 `map:LLM Agent + Tool Learning`）、日期和来源表格，以及每次复核的记录（原来的 `review.runs`）。`split` 的名字在逐篇表执行完之前标为待逐篇执行，执行后记上逐篇表。定期复核据此跳过已经决定的名字，模型和复核 agent 也拿它作参考。
- `tag_log.jsonl`：只追加，每行一条，用 `event` 区分：
  - `rewrite`：执行复核时，每篇论文的每个旧名一行。恢复历史要靠它：只看名字，分不出目标 tag 下哪些论文原来是旧名。

    ```json
    {"event": "rewrite", "date": "2026-12-01", "batch": 1, "post": "2026-05-01-cs.AI.md", "paper": "2605.00001", "from": "Tool-Augmented Agent", "decision": "map", "to": ["LLM Agent", "Tool Learning"], "before": ["Tool-Augmented Agent", "LLM Agent"], "after": ["Tool Learning", "LLM Agent"]}
    ```

    `decision` 是 `map`、`alias`、`split` 或 `drop`；`to` 是给这篇论文的目标，AND 有多个，`split` 是这篇选中的候选，`drop` 是空列表；`before` / `after` 是这次改写前后这篇论文的全部 tag。旧名的位置换成论文上还没有的目标，其他 tag 的顺序不变：上例只加上 Tool Learning，因为 LLM Agent 原来就在。这次加上的 tag 是 `after` 里有、`before` 里没有的。同一篇论文有几个旧名时逐个改写，各记一行，前一行的 `after` 是后一行的 `before`。
  - `probation`：`review_tag_probation` 每结束一个 tag 记一行：tag、开始日期、窗口最后一个更新日、窗口长度、使用次数、cs.AR 次数、结果、判定日期。现在结果只写进本机日志，`tags.json` 里的试用期记录一结束就删掉，通过的 tag 在仓库里查不到。结果取决于当时的规则（已经改过两次），以后按新规则重算不一定一样；调整试用期参数也要看这些记录。
  - `mapped`：`mapping` 改写模型输出时记一行：日期、领域、论文 id、原名、目标。只在模型新输出时记，缓存回放和摘要复用不记，免得重跑时重复。改写前的原名只在模型的原始输出里有，post 里已经是目标，所以要明确记下来，不靠 debug 记录：它在缓存目录里，格式是流式响应的分片，混着重试和重跑，也没有保留的约定。

  `daily.py` 把 `tag_log.jsonl` 加进每天提交的文件；提交信息在已有的 `New tags`、`Tags dropped after probation` 之外，再加 `Tags kept after probation`、`Tags mapped` 两行。
- `tags_full.json`（09-10 整理前的 3,903 个 tag）：每天的运行不用它。清理完成后删除，`consolidate_tags.py` 和它的测试一起退役。2026-12-02 已删除：每天的运行要用的 `load_tag_mapping`、`canonicalize_tag`、`canonicalize_tag_list` 和默认路径搬进了 `arxiv_daily.py`，`tags.json` 里指向它的 `consolidated_from` 和整理时的 `min_frequency` 也删掉了。要看 09-10 整理前的列表，到 git 历史里找（dc35f6d 加入）。

## 5. 一次性清理的流程

脚本是 `pipeline/tag_review.py`。两轮建议互不可见：先导出给复核 agent 的表，等它交回后才跑模型那一轮，模型的结果在这之前不存在。

1. **导出**（`tag_review.py export NN --size N`）：收集所有还没有决定、也不在未完成批次里的列表外 tag，按使用次数从多到少取 N 个。每个名字附上使用次数、cs.AI / cs.AR 次数、第一次和最近一次使用的日期、3 篇例子论文（最早、中间、最近；标题和这篇论文的其他 tag），以及 `prior`：剪枝删掉的附上当时的 notes，revert 的附上当时的决定。
2. **另一个 agent 工具做前期复核**：你把导出的 `.agent.tsv` 和复核说明 `pipeline/docs/tag-review-guide.md` 交给另一个 agent 工具，让它填最后两列 `agent_decision`、`agent_reason`。说明里写了：
   - 决定的取值和用法（第 4 节）；
   - 先读之前两张复核表（`2026-11-27-tag-merge-review.tsv`、`2026-11-28-tag-prune-review.tsv`）的决定和 notes，按你的习惯判断：列表里有更具体的 tag 就不并到大类；合并后的名字不能准确描述论文就不并；cs.AR 的 tag 从宽；
   - 看标题拿不准时，读 post 里的摘要；
   - 只改这两列，不打开同一批次的其他文件。
3. **模型建议**（`tag_review.py propose NN`）：复核 agent 填完每一行后才能运行。prompt 带完整的 tag 列表、复核说明第 4、5 节原文和 11-27 合并复核里的决定，以及每个名字最多 40 篇论文的标题和其他 tag（多于 40 篇时按日期均匀抽取，导出时存在 `.json` 里）。默认由第三个 agent 工具回答：脚本在只读沙箱里调用它，工作目录是临时复制的 `_posts/` 和 `data/tags.json`，它可以自己翻 post、读摘要，而复核表和复核 agent 的答案不在那里（第 5 批起；之前在仓库里运行，靠 prompt 的约束和事后查日志）。prompt 要求它只用这个目录里的文件、只输出 JSON，回答格式用 JSON schema 约束；脚本还会检查每次调用的日志，提到这一批文件名的调用作废，答案不用。每次 20 个名字，4 组同时跑，结果和日志存在缓存的 debug 目录。`--engine pipeline` 仍可用 pipeline 的模型（`call_llm`，`ARXIV_UPDATE_MODEL`），每次 10 个名字。`--again` 在复核表还没填决定时重跑这一轮，原来的结果留在 `.json` 的 `model_runs` 里。逐篇表和 mapping 表的模型那一轮同样默认用这个工具。
4. **合并**（`tag_review.py merge NN`）：先检查复核 agent 交回的表，只有它的两列变了，取值合法，`map` / `alias` 的目标在 `data/tags.json` 里；不合格的列出来，退回重填。再和模型那一轮比较：一致的标 `agree`，`suggestion` 填这个决定；不一致的标 `conflict`。不再加一轮仲裁：由哪一方仲裁，都会偏向自己那一边。
5. **人工复核**：合并写出的 `.tsv`，`conflict` 的行排在前面，两边的决定和理由并排列出，决定相关的列放在左边。填 `decision`：第 4 节的取值之一，同意 `suggestion` 时可以只写 `ok`；`notes` 写理由。**留空表示待定，执行时跳过**。
6. **执行**：每批复核完单独执行、单独提交。决定和这次复核（`source` 指向这批的 TSV）记进 `tag_decisions.json`，改写记进 `tag_log.jsonl`，`alias` 生成 `tag_mapping.json`。顺序是先执行 `add`，再执行 `map`、`alias`、`drop`，这样目标可以是这一批新加的 tag；`split` 的名字这一步不改 post，留给第 7 步。执行的脚本等试点批次复核完再写。
7. **逐篇分流**（`tag_review.py split-export NN`、`split-propose NN`、`split-merge NN`）：为第 6 步执行过的这批 `split` 名字导出一张逐篇表 `YYYY-MM-DD-offlist-tag-review-NN-split`（同样是 `.json`、`.agent.tsv`、`.tsv` 三个文件），每行一篇论文：旧名、候选、arXiv 编号、它出现的 post、标题、摘要和其他 tag。同一篇论文出现在几个 post 里时只占一行，按同一个选择改；标题、摘要和其他 tag 取最新的 post。和名字一样走三轮：复核 agent 按复核说明第 8、9 节填，模型按第 8 节原文、每次 20 篇，`split-propose` 同样要等复核 agent 填完才运行；合并后一致的标 `agree`，冲突的排在前面，最后你决定。每篇的取值：
   - 候选里的一个 tag，或用 ` + ` 连接的几个（这篇同时属于几个方向时）；
   - `drop`：哪个候选都不合适，只删掉这个旧名。论文因此没有列表内 tag 时，进第 8 步。

   只能在候选里选，不能选候选以外的 tag：候选已经过三轮复核，逐篇随意选别的 tag 等于绕过了复核。某个名字逐篇看下来很多篇都不合适时，在逐篇表里标出来，回到名字这一级重新决定。执行（`tag_review.py split-apply NN`）后每篇论文记一条 `rewrite` 事件（`decision` 为 `split`），`tag_decisions.json` 里这个名字的状态改为执行完。选择按 `tag_decisions.json` 里这个名字当前的候选检查，所以回到名字一级加了候选后，逐篇表可以选它。留空的论文不改，这个名字保持待逐篇执行，并记下这些论文（`pending_papers`）；之后在逐篇表里补上决定，用 `split-apply NN --pending` 只执行这些论文。第 1 批的 Attribution 就是这样：7 篇讲生成答案出处归因的论文原候选都不合适，补了候选 Data Provenance（记在它的 `history` 里）后，6 篇改成 Data Provenance，1 篇 `drop`。
8. **兜底**：全部批次执行完后，仍然没有列表内 tag 的论文（原来只有长尾 tag 且没被映射的、`drop` 后没有列表 tag 的、09-10 之后的 6 篇）补上列表内 tag，不改摘要。2026-12-02 定的做法（最初写的是用现在的 prompt 重新打 tag）：
   - **只加列表内 tag，现有 tag 都保留**：`keep` 的名字是复核定下要留的；没执行的 `drop` 等论文有了列表内 tag 后用 `retry-drops` 补删（见下）。个别论文因此会有 4 个 tag。
   - **每篇的取值**：一个列表内 tag，或用 ` + ` 连接的两个（和每天的 prompt 一样最多两个）；或 `none`：列表里没有贴切的 tag，不硬套，记为例外。不造新 tag：只用在旧论文上的新 tag 在试用期里攒不到使用次数，21 个更新日后又会被删掉。这时剩下的多是交叉投到 cs.AI 的纯数学、物理、语言学论文（如 Group Theory、Potential Theory、Topological Phononics）。
   - **三轮复核**，和逐篇分流一样（`tag_review.py fallback-export`、`fallback-propose`、`fallback-merge`、`fallback-apply`，文件 `YYYY-MM-DD-fallback-review.*`，复核说明第 12、13 节）：每篇论文一行，同一篇出现在几个 post 里只占一行；带标题、arXiv 分类、原文摘要和 comments（从保存的列表页取），以及现有 tag 和各自的状态（`keep`、`drop` 未执行、未决定）。模型那一轮的 prompt 带复核说明第 12 节原文，其中包括每天的 prompt 打 tag 的规则，和完整的 tag 列表。
   - **执行**：选中的 tag 加到这篇论文没有列表内 tag 的每个 post 上，每处记一条 `rewrite` 事件（`decision` 为 `fallback`，`from` 为空，批次为 `fallback`）；`tag_decisions.json` 记一条 `fallback` 复核，列出每篇加了什么、哪些是 `none`、哪些留空待定。然后运行 `retry-drops`。
   - **以后**：记为 `none` 的论文，之后导出时跳过；留空的下次再导出。试用期没通过的 tag 以后还会让个别论文没有列表内 tag，定期复核（第 7 节）时再导出一次。试用期没通过的名字本身怎么处理归第 7 节，不在这一步。
   因为会让论文没有列表内 tag 而没执行的 `drop`（第 6、7 步记在 `tag_decisions.json` 这批复核的 `drop_blocked` 里），论文后来经别的名字改写有了列表内 tag 时，用 `tag_review.py retry-drops` 补删：改写事件沿用原来那批的批次，这次补删作为一条 `drop-retry` 复核记下删了哪些、哪些仍删不掉。名字的决定后来改过的，脚本拒绝补删。

**批次**：按使用次数从多到少切，每批约 200 个名字，约 17 批。第 1 批是约 100 个的试点，包含全部 20 次以上的名字：对比两轮建议和你的决定差在哪，修改模型的 prompt 和复核说明后再继续。前 4–5 批就覆盖约 70% 的使用。

**mapping 的整理**在试点之后单独出一张表（`tag_review.py mapping-export`、`mapping-propose`、`mapping-merge`，文件 `YYYY-MM-DD-mapping-review.*`，复核说明第 10、11 节）。2026-11-29 第 1 批之后，`mapping` 有 4,209 条：

- 4,106 条指向自己，删掉，不影响行为；
- 9 条只差写法（7 条写法统一，加上 LLM-as-a-judge、Code Agents 两条复核改并），`tag_dedupe_key` 已经覆盖，删掉；
- BIM 和第 1 批定的 4 个 `alias` 不用复核，保留；
- 其余 89 条语义合并逐条定为 `alias`（留在 `mapping`）或 `map`（从 `mapping` 删掉）。它们的历史已经在 11-27 ~ 28 改写过了，这一步只决定运行时还要不要改写这个名字。其中 Agent Theory 的目标 Agency Theory 在 11-28 剪枝时离开了列表，只能 `map`。

复核完用 `tag_review.py mapping-apply` 执行：决定记进 `tag_decisions.json`（`batch` 为 `mapping`，BIM 也补记为 `alias`），`tag_mapping.json` 按第 4 节改成只有 `mapping`，由 `tag_decisions.json` 里全部 `alias` 决定生成；原来的 `review` 移到 `tag_decisions.json` 的 `earlier_reviews`。写入前逐个名字比较新旧 mapping 在运行时的改写，变化只能来自定为 `map` 的条目和 `tag_dedupe_key` 已覆盖的写法。`apply` 遇到 `alias` 时也重新生成 `mapping`，mapping 还没整理时拒绝执行。

2026-11-29 执行：89 条里 12 条留作 `alias`、77 条改为 `map`，`mapping` 从 4,209 条变成 17 条（12 条加上 BIM 和第 1 批的 4 条），运行时只有这 77 个旧名不再被改写。

**长尾**（2026-12-01 决定）：用过 5 次以上的名字在 5 批里全部决定完（861 个），剩下 2,426 个用过 1–4 次的名字（4,172 次使用：4 次 203 个、3 次 304 个、2 次 529 个、1 次 1,390 个）。每批加大到 500 个名字，因为每个名字只有 1–4 篇论文；只有一篇论文的名字不能 `split`（名字一级的决定就是逐篇的决定），复核说明和脚本都这样要求，那几批就不用逐篇那一步。最初按使用次数判断（只用过 1 次），但同一篇论文可能出现在几个 post 里：第 7 批的 500 个名字里，82 个用过 2 次却只有一篇论文。所以从第 7 批起，输入表多一列 `paper_count`（论文篇数），按它判断。

**名字一级完成**（2026-12-02）：10 批（100、200、200、200、161、500、500、500、500、426 个）共决定 3,287 个名字，post 里已没有未决定的列表外 tag（11-28 统计时是 3,288 个，之后每天的更新改了列表和 post）。

| 决定 | 名字数 |
|---|---:|
| `map`，一个目标 | 2,136 |
| `map`，几个目标（AND） | 243 |
| `add` | 206 |
| `keep` | 203 |
| `drop` | 202 |
| `split` | 196 |
| `alias` | 101 |

- 改写 9,713 处，涉及 246 个 post、7,929 篇论文；196 个 `split` 名字的逐篇表共 1,010 篇论文，全部执行完。
- tag 列表从 860 个变成 1,077 个：206 个来自 `add`，ASIC 是复核第 3 批时手动加的，另外 10 个是每天的更新新加的。`mapping` 从整理后的 17 条变成 114 条：101 个 `alias` 决定、mapping 整理留下的 12 条和 BIM。
- 第 3–10 批（模型那一轮用第三个 agent 工具，2,987 个名字）两轮一致 1,864 个（62%），最终只改了其中 1 个；冲突的 1,123 个，最终取复核 agent 的 759 个（68%）、模型的 353 个（31%），两边都不取的 11 个。
- 删掉会让论文没有列表内 tag、所以没执行的 `drop` 共 27 处（17 个名字，含 Attribution 逐篇表里的 1 处）。其中 21 处的论文后来经别的名字改写有了列表内 tag，2026-12-02 用 `retry-drops` 补删了，剩 6 处（6 个名字、4 篇论文）。
- post 里还有 208 个列表外名字（559 次使用）：202 个是 `keep`（203 个 `keep` 里的 Normalization 后来由每天的更新加进了列表），6 个是上面仍删不掉的 `drop`。
- 没有列表内 tag 的论文从 377 篇（09-10 之前 371 篇、之后 6 篇）降到 14 篇（15 处）：4 处是上面没执行的 `drop`，11 处只有 `keep` 的名字。它们留给第 8 步。

**兜底完成**（2026-12-02，`2026-12-02-fallback-review.tsv`）：12-01 的更新里有两个 tag 没通过试用期，2611.19167 只剩其中的 History of Computing，所以兜底时是 15 篇论文（16 处）。三轮复核的结果：

- 5 篇加了列表内 tag，其中 3 篇各加两个（如 2502.06866 加 Computational Social Science 和 Economic Modeling）。两轮在这 5 篇上都主张加 tag，只是选的不同，最终 3 篇合并了两边的 tag，2 篇取复核 agent 的。
- 10 篇记为 `none`：两轮都选 `none` 的 5 篇是交叉投到 cs.AI 的纯数学和理论语言学论文；另外 5 篇（网络初始化、实验天体语言学、声子陈绝缘体、植物启发 AI 的立场论文、Logic Theorist 的复原）模型那一轮套了 Representation Learning、Acoustics、Automated Theorem Proving 等 tag，最终按复核 agent 选 `none`。模型那一轮明显更倾向于加 tag。
- 加了 tag 之后，`retry-drops` 补删了这些论文上没执行的 5 处 `drop`；剩下 1 处在 `none` 的 2607.22988 上（Combinatorial Structures），删不掉。
- 之后没有列表内 tag 的论文只剩这 10 篇（11 处），都记为例外，满足第 9 节的完成标准。post 里还有 205 个列表外名字：202 个 `keep`、1 个删不掉的 `drop`，以及试用期没通过的 History of Computing 和 Cosmology Simulation（归第 7 节的定期复核）。

每批在 `pipeline/docs/todos/` 下有三个文件，都以 `YYYY-MM-DD-offlist-tag-review-NN` 开头：`.json` 是这批的输入，之后加上模型的决定，记录进度；`.agent.tsv` 给复核 agent；`.tsv` 是人工复核表。

## 6. 执行时的注意事项

1. 改写历史 post 时，用和 11-27 ~ 28 相同的流程：按 `tag_dedupe_key` 匹配，新名字过一遍 `style_tag`，改完用 `rebuild_tag_overview` 重建每个改动 post 的开头汇总；验证 diff 里只有 Tags 行、分段汇总行和「整体趋势」行，`validate_md` 结果和改写前一致。
2. 同一篇论文映射后出现重复 tag 要合并；任何一步都不能让论文没有 tag。
3. **`tag_mapping.json` 只由复核生成**：它来自 `tag_decisions.json` 里的 `alias` 决定，不要手改。原来生成它的 `consolidate_tags.py` 会按自己的规则重算、覆盖复核的结果，已在 2026-12-02 删除。
4. 摘要复用读的是旧 post 的 tag，而且只复用 tag 都在列表里的论文：改写后，复用到新 post 的 tag 也会是新名字，原来因为带列表外 tag 不能复用的旧论文也能复用了。
5. `add` 会改 tag 列表，影响 prompt 缓存；其余决定只改 post 和记录，`alias` 还改 `tag_mapping.json`。

## 7. 以后：定期复核

- **手动删除的 tag**：以后的剪枝复核表加一列，删的时候同时决定历史 post 里怎么处理（取值同第 4 节），删和改写一次完成，不进定期复核。
- **试用期的结果**：定期复核（例如每月一次）读 `tag_log.jsonl` 里上次复核之后的 `probation` 记录：
  - **没通过、被用过的**：按第 4 节决定，一般是 `map`、`alias`、`drop` 或 `keep`。没被用过的不用看，post 里没有它。
  - **通过的，做重复检查**：判断它和列表里已有的 tag 是不是同一个概念（同义词、换了个说法，或者完全包含在另一个 tag 里），参考 `data/tag_decisions.json` 里过去的决定。判断为重复的出表给你确认；确认后，post 里的使用改成已有的 tag（记进 `tag_log.jsonl`），这个 tag 从列表删掉，是同义词的同时加 `alias`。
  - **通过的，做恢复检查**：`tag_log.jsonl` 里有旧 tag 就是它的 `rewrite` 时，建议把这些论文改回来：去掉那次改写加上的 tag（`after` 里有、`before` 里没有的），在原来的位置放回旧名。之后这篇论文的 tag 又改过（现在的 tag 不等于那次的 `after`）的，出表确认，不自动改。`add` 加进列表的 tag 也做这项检查。
- 定期复核和一次性清理用同一套三轮流程：模型给建议，另一个 agent 工具按复核说明独立复核，最后由你决定，重复检查也一样。每次一张表，量不大：09-10 以来每个更新日约 3.5 个新 tag，约四分之三留下，现在试用期中有 90 个。
- tag 页可以在清理完成前上线：还没有决定的列表外 tag 暂时不进 tag 页。

## 8. mapping 的去留

先保留，只放 `alias` 和 BIM。命中记在 `tag_log.jsonl` 的 `mapped` 里（第 4 节）。运行 2–3 个月后看命中次数：如果很少，而且重复检查能接住这些同义词，就删掉 `tag_mapping.json` 和读取它的代码，只靠重复检查，`tag_decisions.json` 里的 `alias` 决定留作历史；代价是已知的同义词每次回来都要在列表里待满试用期，才会被检查发现。

## 9. 完成标准

- 每篇论文至少有一个列表内 tag，或在第 8 步记为例外（`none`）。
- post 里每个列表外 tag 都在 `data/tag_decisions.json` 里有决定，`split` 的名字逐篇都执行完；`keep` 的单独列出名字和数量。
- 每批的 `validate_md` 结果和改写前一致。
- `tag_mapping.json` 只剩 `alias` 和 BIM，并且和 `tag_decisions.json` 一致；`data/` 下的 tag 文件是第 4 节的 4 个（`tags_full.json` 已于 2026-12-02 删除）。
- `tag_log.jsonl` 里有 `probation` 和 `mapped` 记录，并随每天的提交进仓库。

---
title: "tag 语义合并复核"
date: "2026-11-27"
status: "PARTIALLY APPLIED"
---

## 1. 背景

2026-09-10 的 tag 整理（`consolidate_tags.py`，dc35f6d）在 `data/tag_mapping.json` 里写了 124 条改名。其中 8 条只是统一写法，已经在 2026-11-27 和 41 组单复数、大小写变体一起改写进历史 post；同时按标题大小写规则（连字符两边都首字母大写，虚词小写，如 Pre-Training、LLM-as-a-Judge）统一了 30 种写法。剩下 117 条是语义合并：91 条把细分方向并入大类（family），26 条去掉了名字里的修饰（prefix）。

这 117 条从没改写进历史 post：2026-04 到 09 的 post 里还有 878 处使用。它们对新论文影响很小：这些旧名不在 prompt 的 tag 列表里，09-10 之后模型只输出过 17 次，再由 pipeline 改成合并后的名字。所以这里的决定主要影响历史 post 和以后的词表。

有些合并不对或丢了信息，例如 LLM Ensemble → LLM Evaluation、Code Review → Code Generation、LLM Unlearning → LLM Alignment（词表里本来就有 Machine Unlearning，09-10 之后用了 112 次）。所以逐条复核，再一起执行。

## 2. 表格

`2026-11-27-tag-merge-review.tsv`，制表符分隔，按历史使用次数从多到少排列：

| 列 | 含义 |
|---|---|
| `old` | 被合并的旧名 |
| `merged_into` | 现在 mapping 里的目标 |
| `reason` | `family`（并入大类）或 `prefix`（去掉修饰） |
| `post_uses` | 历史 post 里的使用次数 |
| `model_uses_since_0910` | 09-10 之后模型输出这个旧名的次数（从 debug 记录还原） |
| `suggestion` | 我的建议，见下 |
| `readd` | 建议撤销且历史用了 10 次以上的，是否加回 prompt 词表 |
| `note` | 建议的理由 |
| `decision` | 复核结论；**留空表示待定，执行时跳过** |

`suggestion` / `decision` 的取值：

- `keep`：保留合并。历史 post 里的旧名改成 `merged_into`。合并后的名字仍然准确描述论文（例如 KV Cache Management → KV Cache）。
- `revert`：撤销合并。历史 post 保留旧名，mapping 里这条改回原样。`readd` 为 `yes` 时把旧名加回 `data/tags.json`，模型以后能再用它。
- `retarget:<tag>`：改并到另一个已有 tag。历史 post 改成 `<tag>`，mapping 也改成指向它。

建议汇总：keep 78 条（428 处），revert 22 条（357 处），retarget 17 条（93 处）。建议加回词表的 6 个：LLM-as-a-Judge（184）、Neural Architecture Search（74）、Code Understanding（18）、Code Quality Assessment（16）、Code Search（15）、Code Review（13）。

判断依据：合并后的名字仍然准确描述原论文就 keep；名字不对，或明显比原名宽泛很多，就 revert；词表里已有更合适的 tag 就 retarget。只用了 1–2 次的细分名，除非合并明显错了，一律建议 keep。

## 3. 执行记录

2026-11-28 执行了已填 `decision` 的 52 条：keep 24 条、revert 13 条、retarget 15 条。复核时有 9 条改动了建议，例如 LLM Calibration → Model Calibration、LLM Pruning → Pruning、LLM Persona → Persona、Agent Trust → Agent Safety、Code Deobfuscation → Reverse Engineering，Code Optimization 改为 revert 并加回列表。

- 历史 post：81 个 post 里 302 处 tag 改成 keep / retarget 的目标，35 行因此少了一个重复 tag；每个改动 post 的开头汇总已重建。revert 的旧名留在原处（364 处）。
- `data/tags.json`：加回 7 个 tag，不进试用期：LLM-as-a-Judge、Neural Architecture Search、Code Understanding、Code Optimization、Code Quality Assessment、Code Search、Code Review。
- `data/tag_mapping.json`：revert 的条目改回自身映射，retarget 的指向新目标（`reason` 记为 `review`），并在 `review` 字段记录这次执行。
- 09-10 之后模型自己输出过这些旧名 10 次，都在 09-10 当天的调试记录里，对应论文不在那天的 post 中，没有需要补改的新 post。

**待定的 65 条（212 处使用）保持原样**：历史 post 保留旧名，mapping 仍把模型输出的旧名改成合并后的名字。其中 LLM-as-Judge 只是 LLM-as-a-Judge 的另一种写法，可以考虑标成 `retarget:LLM-as-a-Judge`。

**注意**：重新运行 `consolidate_tags.py` 会按它自己的规则重算 `tag_mapping.json`，覆盖这次复核的结果。以后要重跑整理，先把这张表的决定合并进它的规则。

## 4. 执行步骤（剩余条目定下来之后）

1. 按 `decision` 改 `data/tag_mapping.json` 的 `mapping`、`aliases`、`reason` 和计数。
2. 用新的 mapping 改写历史 post 的 Tags 行，并用 `rebuild_tag_overview` 重建每个改动 post 开头的分段 tag 汇总和「整体趋势」。
3. `readd` 的 tag 加回 `data/tags.json`，不进试用期：它们在历史 post 里都用了 10 次以上。
4. 验证：`validate_md` 结果和改写前一致；改写后 diff 里只有 Tags 行、分段汇总行和「整体趋势」行。

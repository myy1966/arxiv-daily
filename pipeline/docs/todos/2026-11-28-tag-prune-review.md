---
title: "tag 列表清理复核"
date: "2026-11-28"
status: "APPLIED"
---

## 1. 背景

`data/tags.json` 是每批 prompt 里给模型选的 tag 列表，现在有 982 个。2026-11-27 起，新 tag 要走 30 天试用期（用够 3 次才留下），但之前进入列表的 tag 没有经过这一步，其中不少已经很少用到。

这次只看两类以外的 882 个 tag，以下两类不参与：

- 试用期中的 90 个：它们由试用期规则处理；
- 2026-11-28 复核合并时加回的 10 个（LLM-as-a-Judge、Code Review、Model Fingerprinting 等）：它们在 09-10 之后一直被合并掉，近期使用次数天然为 0。

门槛按 2026-09-10 整理以来（约 2.5 个月，cs.AI 26,105 篇、cs.AR 1,052 篇）的使用次数计算，**少于 5 次**的进清单。cs.AR 的论文量只有 cs.AI 的 1/25，所以在 cs.AR 用过 2 次以上的不进清单，因此保住了 9 个，例如 Network-on-Chip、CXL、Cache Policy、Hardware Trojan Detection。最后共 138 个。

## 2. 移出意味着什么

- 只从 prompt 的 tag 列表里拿掉，历史 post 不变，`tag_mapping.json` 也不变。
- 模型以后给新论文选 tag 时看不到它，会改用列表里别的 tag（`similar_in_list` 列给出可能的替代）。
- 模型如果又新建了这个 tag，它会按新 tag 走 30 天试用期，用够 3 次就留下。
- 摘要复用：旧摘要的 tag 不在列表里就重新生成。全部 post 里只有 2.3% 的论文带这 138 个 tag 之一，所以每天大约多生成 1–3 篇。

## 3. 表格

`2026-11-28-tag-prune-review.tsv`，制表符分隔，按 09-10 以来使用次数从少到多排列：

| 列 | 含义 |
|---|---|
| `tag` | tag 名 |
| `uses_since_0910` | 09-10 以来的使用次数（`cs_ai` / `cs_ar` 分开计） |
| `uses_all_time` | 所有 post 里的使用次数 |
| `last_used` | 最近一次出现在 post 里的日期 |
| `in_list_since` | `2026-09-10 list` 表示 09-10 整理时就在列表里，否则是之后第一次使用的日期 |
| `similar_in_list` | 列表里名字相近、会保留的 tag，括号里是 09-10 以来的使用次数 |
| `latest_paper` | 最近一篇用到它的论文 |
| `suggestion` | 都是 `remove` |
| `decision` | 填 `remove` 或 `keep`；**留空表示待定，执行时跳过** |
| `notes` | 复核时写的理由，`remove` 的行写了模型可以改用的 tag |

值得留意的两类：

- `similar_in_list` 为空的 37 个：列表里没有相近的 tag，移出后这个方向在新论文上可能只剩更宽泛的 tag。
- 09-10 之前用过 20 次以上的 36 个：曾经常用，现在模型多半已经改用别的 tag（比如 Personalized Federated Learning → Federated Learning）。

## 4. 执行记录

2026-11-28 按复核结果执行：移出 122 个，保留 16 个（例如 GAN、Answer Set Programming、Fuzzing、Entity Resolution、Virtual Try-On，理由见 `notes`）。

- `data/tags.json`：982 → 860 个 tag，其余 tag 顺序不变，试用期记录不受影响。prompt 里的 tag 列表短了 13%（18,948 → 16,495 字符）。
- 每个移出 tag 的 `notes` 里至少有一个替代 tag 仍在列表中。
- 按 Confidence Calibration 一行的备注，`tag_mapping.json` 把它改并到 Model Calibration（`reason` 为 `review`，记在 `review.runs`），历史 post 里 24 个 post 的 30 处改写，开头汇总已重建。
- 验证：改动 post 的 `validate_md` 结果与改写前一致（35 条警告，0 错误）。

## 5. 执行步骤（以后清理时参照）

1. 从 `data/tags.json` 的 `tags` 里删掉 `decision` 为 `remove` 的 tag。被删的 tag 若有试用期记录也一起删（这次的清单里没有）。
2. 删除的位置分散在列表中间，下一次运行第一个 batch 的 prompt 缓存命中会变低，之后恢复。
3. 验证：`tags.json` 里不再有这些 tag；其他 tag 的顺序不变；测试全部通过。

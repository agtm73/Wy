---
name: paper-to-academic-slides
description: 把论文转成可编辑学术汇报 PPT。用于「论文转学术 PPT」「把这篇 paper 做成组会/答辩 slides」这类请求：先从 PDF 抽出论文主线，再做页级主张与证据映射，最后生成带讲稿备注、可导出预览、可逐页编辑的 .pptx。
---

# 论文转学术 PPT

把一篇论文从「连续叙述」重写成「页级表达」：一页一个主张，主张后面挂着论文里的图、表或结论，并且能讲、能核验、能改。

本 Skill 负责**结构重写**，不负责论文精读结论的生成，也不负责美化科研绘图。

## 何时用

- 「把这篇论文做成汇报 PPT」「组会 slides」「答辩用 10 页」
- 需要保留页级出处（每页能回溯到原文页码/图号/表号）
- 需要讲稿备注，而不是把页面文字念一遍

不适用：纯排版美化、从零生成科研图、论文写作润色。

## 输入与输出

**输入**（评测环境按 `Runtime contract` 提供）

| 来源 | 说明 |
|---|---|
| `/input/case.json` | 案例输入：论文路径、`output_contract`、页数上限、语言、模板（可选） |
| `/input/task.md` | 题面与交付要求 |
| `/input/environment/resources.yaml` | 环境预置工具清单（存在则先读） |

**输出**（写到 `/app/output`）

| 文件 | 作用 |
|---|---|
| `slides.pptx` | 可编辑演示文件，逐页可改，含讲稿备注 |
| `slides.evidence.json` | 页级证据映射：每页 → 页码 / 章节 / 图表编号 / 引文 |
| `result.json` | 结构化结果：`case_id`、输出清单、证据、状态、不确定性、变更记录 |
| `previews/*.png` 或 `.pdf` | 真实渲染件；渲染器不可用时要如实记录，不能假装 |

工作目录用 `/app/work`（中间产物：`pages.json`、`plan.json`、`verify.json`）。

## 快速开始

```bash
# 一条命令跑完抽取 → 草稿 → 生成 → 自检
python3 scripts/p2s.py all \
  --pdf /input/paper.pdf \
  --work /app/work \
  --out /app/output \
  --max-slides 10 \
  --lang zh

# 若案例给了模板，加上 --template /input/template.pptx
```

然后**必做**两步：

```bash
python3 scripts/p2s.py result \
  --case /input/case.json \
  --deck /app/output/slides.pptx \
  --pdf /input/paper.pdf \
  --verify /app/work/verify.json \
  --out /app/output/result.json \
  --status complete
```

## 工作流（按预算设计）

评测预算：**64 次模型请求 / 900 秒 / 单次回复 16384 tokens**。不要反复渲染试错。

1. **读契约**（1 次）：读 `/input/case.json`，记下 `output_contract` 的字段名、页数上限、语言、是否有模板。
2. **跑管线**（1 次命令）：`p2s.py all` 一次产出 `plan.json` + `slides.pptx` + `verify.json`。
3. **改主线**（关键步骤）：读 `plan.json`，只改这些字段——
   - `slides[].title`：一句主张，不要写成章节名
   - `slides[].claim`：这一页要证明的那句话
   - `slides[].bullets`：2–3 条可讲述的短语，单条 ≤ 40 字
   - `slides[].evidence`：**只允许改成真实存在的页码/引文**
   - 页序：把 `index` 调成讲述顺序
4. **重建**：`p2s.py build --plan ... --out ...`，再 `verify`，最后 `result`。

改一页就重建一次是浪费预算：把所有改动写进 `plan.json`，只重建一次。

## plan.json 是什么

它是「叙事决策」和「机械装配」之间的唯一接口。脚本只负责把 JSON 变成幻灯片，判断留给人/agent。字段说明见 `references/plan-schema.md`。

要点：

- `kind`: `title` / `content` / `figure` / `table`
- `figure`/`table` 页会自动画一个「图框」，标注原文图号和页码，**不复制论文像素**
- 没有 `evidence` 的页面会被 `verify` 记为缺证据，不要留空

## 证据与诚实规则

这些是评分里「结果正确性」的核心，违反会直接扣分：

1. **数字必须来自原文**。页面上出现的每个数值，`verify` 会回查 `pages.json`；查不到会报 `number_unverified`。要么删掉，要么回到原文核对。
2. **图号表号不能张冠李戴**。`find_reference_sentence` 只认 `Figure N`/`Table N` 各自的编号；不要混用。
3. **不复制论文图像当数据**。图框是「指路牌」，不是「示意图」。若案例另外提供了原始图片文件，可以自行插入幻灯片，并在该页 `evidence` 里写清图片来源与页码；脚本默认不插图。
4. **扫描件/加密 PDF** 抽不出文本时，用环境的 OCR 工具，把结果写成带 `===== PAGE N =====` 分隔的文本，再 `p2s.py extract --pdf dump.txt`。
5. **做不到就说做不到**：`result.json` 的 `uncertainty` 必须写真实缺口（例如「图 3 为扫描图像，无法确认坐标轴单位」）。

## 模板

- 案例给了 `.pptx` 模板：`--template` 传进去。脚本按占位符角色（标题/正文）套用，保留母版与配色，不覆盖主题。
- 没给模板：用内置 16:9 学术版式（深蓝标题 + 强调线 + 页脚出处 + 页码）。
- 模板占位符不足时，脚本回退到文本框，不删改原模板的其他页。

## 失败处理

| 现象 | 处理 |
|---|---|
| `no PDF text backend worked` | 用平台 `pdf-text-tool` 导出文本，走文本入口 |
| 文本抽出但为空 | 扫描件，转 OCR |
| `python-pptx is required` | `python3 -m pip install python-pptx`；仍失败则只交 `plan.json` + `result.json` 并标 `status: failed` |
| LibreOffice 不可用 | `verify` 会写 `render.available: false`；如实报告，不要伪造预览图 |
| 页数超限 | 调 `--max-slides`，优先砍支撑性结果页，保留主线 |
| 数字核对失败 | 回原文改数，或降级为定性表述并在 `uncertainty` 说明 |

## 自检清单（提交前）

- [ ] `verify.json` 里 `errors` 为空
- [ ] 每页都有 title、notes、evidence
- [ ] 页面数字全部能在原文找到
- [ ] 讲稿不重复页面文字，含过渡与追问预案
- [ ] `result.json` 有 `case_id`、`status`、`sources`、`uncertainty`
- [ ] 渲染件真实存在，或明确标注不可用
- [ ] 资源总量 ≤ 50 个文本文件、单文件 ≤ 500KB、总计 ≤ 2MB

## 文件

```
SKILL.md
scripts/p2s.py                 抽取 / 规划 / 生成 / 自检 / 结果汇总
references/plan-schema.md      plan.json 字段与改写规范
references/result-contract.md  result.json 与 output_contract 对齐规则
examples/plan.example.json     最小示例（示例数据，非正式案例）
examples/result.example.json   最小结果示例（示例数据，非正式案例）
```

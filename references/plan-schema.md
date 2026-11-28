# plan.json 字段与改写规范

`plan.json` 是叙事决策与机械装配之间的唯一接口。`p2s.py build` 只读它，不改它。

## 顶层

| 字段 | 类型 | 说明 |
|---|---|---|
| `schema` | string | 固定 `paper2slides/plan/v1` |
| `language` | `zh` \| `en` | 页面语言 |
| `source` | object | `pdf` / `pages` / `backend`，来自抽取阶段，不要改 |
| `sections` | array | 识别到的章节边界，只读参考 |
| `figures` | array | 识别到的图/表及图注、页码，只读参考 |
| `number_claims` | array | 原文中含数值+单位的句子，改写时的素材库 |
| `template` | string? | 模板路径（`--template` 会覆盖） |
| `slides` | array | **要改的就是这里** |
| `hints` | object | 生成器自述，可忽略 |

## slides[]

| 字段 | 必填 | 说明 |
|---|---|---|
| `index` | 是 | 讲述顺序，从 1 连续 |
| `kind` | 是 | `title` / `content` / `figure` / `table` |
| `title` | 是 | 一句主张。不要写「方法」「结果」这种章节名 |
| `claim` | 是 | 这一页要证明的那句话，完整句，≤170 字 |
| `bullets` | 是 | 0–3 条，可讲述的短语，单条 ≤100 字；图/表页通常为空 |
| `evidence` | 是 | 至少一条锚点，见下 |
| `notes` | 是 | 讲稿：过渡、强调点、被追问时的补充证据；不要复述页面文字 |

### evidence[] 锚点

| 字段 | 说明 |
|---|---|
| `page` | 原文页码（1 起） |
| `section` | 章节 key（`abstract` / `method` / `results` / `conclusion` / `正文`） |
| `quote` | 原文引文，用于复核；写成原文里有的话 |
| `figure` | 仅图/表页：`Figure 1` / `Table 2` |

## 改写规范

1. **一页一主张**。标题是结论，不是目录项。
   - 差：`实验结果`
   - 好：`自注意力层的路径长度与序列长度无关`
2. **页序讲得通**：问题 → 做法 → 证据 → 边界 → 结论。可以合并，不要按论文章节顺序平铺。
3. **数字不搬运就删**。要写就写与原文完全一致的值和单位；`verify` 会回查。
4. **图/表页只放一条主张**，讲的是「这张图证明了什么」，不是「图中有什么」。
5. **讲稿写页面上没有的话**：为什么跳到这一页、这页最容易被问什么、答不上来时回到原文第几页。
6. **不确定就留白**：拿不准的细节不要写进页面，写进 `result.json` 的 `uncertainty`。

## 最小示例

见 `examples/plan.example.json`。示例里的论文内容仅用于说明结构，不要当作正式案例答案。

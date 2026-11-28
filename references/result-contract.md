# result.json 与 output_contract 对齐

`result.json` 要在 `/app/output` 根目录，同时满足两件事：

1. 携带本次案例的 `case_id`
2. 覆盖 `case.json` 中 `output_contract` 声明的字段

## 生成方式

```bash
python3 scripts/p2s.py result \
  --case /input/case.json \
  --deck /app/output/slides.pptx \
  --pdf /input/paper.pdf \
  --verify /app/work/verify.json \
  --out /app/output/result.json \
  --status complete \
  --uncertainty "示例：图 3 为扫描图像，坐标轴单位未能确认"
```

脚本会读取 `case.json` 的 `output_contract`，把字段名写进 `output_contract_keys`，并列出其中当前结果文件尚未覆盖的键（`output_contract_missing`）。

**`output_contract_missing` 非空时，必须逐项补齐后再提交**：契约字段是评审可核验的接口，缺一项就是缺一项。

## 固定字段

| 字段 | 含义 |
|---|---|
| `case_id` | 案例标识，取自 `case.json`（`case_id` / `id` / `caseId`） |
| `status` | `complete` / `partial` / `failed`，必须与实际情况一致 |
| `deck` | 生成的 `.pptx` 路径 |
| `evidence_map` | 页级证据映射文件路径 |
| `slides[]` | 每页的 index / title / claim / evidence 摘要 |
| `sources` | 事实来源（原文 PDF 与页码规则） |
| `uncertainty` | 真实缺口，逐条说明；**不要为空凑数，也不要隐瞒** |
| `changes` | 相对草稿做了什么改动 |
| `verify_report` / `render` / `issues` | 自检结论与渲染状态 |

## status 的判定

| 取值 | 何时用 |
|---|---|
| `complete` | 页数达标、每页有证据、数字核对通过、渲染件存在或已声明不可用 |
| `partial` | 主线成立但缺页、缺图框、或某页证据不完整；在 `uncertainty` 写明缺什么 |
| `failed` | 未能产出可打开的 `.pptx`；保留 `plan.json` 与错误信息，不要伪造成功 |

## 诚实底线

- 不虚构分数、评测结论、运行日志
- 不把示例当正式案例结果
- 渲染器不可用时写 `render.available: false`，不要贴截图冒充

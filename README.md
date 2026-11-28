# paper-to-academic-slides

把一篇论文转成**可编辑的学术汇报 PPT** 的 DeepSeek Harness Skill。参赛作品，对应 Playground 赛题「论文转学术 PPT」（`ppt-c7b80f0d`）。

## 它解决什么

论文是连续叙述，PPT 是页级表达：一页一个主张，主张后面挂着论文里的某张图、某张表或某段结论，还要能在给定模板里排得下、讲得通、打开就能放映。这个 Skill 负责这次**结构重写**，不负责改论文结论、不负责美化科研绘图。

## 结构

```
SKILL.md                        工作流、契约、诚实规则、失败处理
scripts/p2s.py                  extract / plan / build / verify / result / all
references/plan-schema.md       plan.json 字段与改写规范
references/result-contract.md   result.json 与 output_contract 对齐规则
examples/plan.example.json      最小示例（示例数据）
examples/result.example.json    最小结果示例（示例数据）
```

## 怎么用

```bash
python3 scripts/p2s.py all --pdf /input/paper.pdf --work /app/work --out /app/output --max-slides 10 --lang zh

python3 scripts/p2s.py result --case /input/case.json \
  --deck /app/output/slides.pptx --pdf /input/paper.pdf \
  --verify /app/work/verify.json --out /app/output/result.json --status complete
```

产出：`slides.pptx`（逐页可编辑、带讲稿备注）、`slides.evidence.json`（页级证据映射）、`result.json`（契约字段 + 状态 + 不确定性）。

## 设计取舍

**判断留给模型，装配交给脚本。** 评测预算只有 64 次请求 / 900 秒 / 单次 16384 tokens，反复渲染试错会直接耗光。所以脚本一次产出草稿 `plan.json`，模型只改叙事字段，再重建一次。

**不复制论文像素。** 图/表页画的是「指路牌」：标注原文图号与页码，避免把示意图当实验数据。

**数字必须可回查。** 页面上出现的每个数值，`verify` 都回查原文，查不到就报 `number_unverified`，要么删掉要么核对。

**模板只改占位符。** 套用案例模板时写入模板自己的占位符，保留母版、配色与项目符号层级。

## 实测

以 *Attention Is All You Need*（15 页）验证：15 页 → 7 页，`verify` 0 errors / 0 warnings；模板模式另测一遍。渲染逐页目视检查，修掉过三个缺陷：装饰线穿标题、标题页重复渲染、模板正文与文本框重叠导致双项目符号。

## 诚实声明

- 示例文件里的论文内容只用于说明结构，不是正式案例答案。
- 评测机上的 `python-pptx` / LibreOffice / `pdf-text-tool` 可用性未经本仓库验证；脚本对缺失后端有回退与明确报错。
- 提交轨迹为真实会话导出，凭据已脱敏。

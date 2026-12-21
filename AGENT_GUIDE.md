# AGENT_GUIDE · 每日自动化执行手册（v2）

> 面向前来接手的自动化 Agent。项目目录 `C:\Users\UncleC\WorkBuddy\2026-12-22-03-02-41\market-predict-daily`；Python 用系统解释器 `C:\Python314\python.exe`（不要用 `~/.workbuddy/binaries` 里那个，已损坏），命令走 PowerShell 工具。

## 步骤

1. 抓快照：`& "C:\Python314\python.exe" "scripts\fetch.py"`（cwd 为项目根目录）。
   - 产出 `data/snapshots/<RUN_DATE>.json`（同名已存在则保留不改）与 `data/LATEST_CONTEXT.md`。
   - 记下输出里的 `RUN_DATE=<D>`（北京日期）；命令失败则直接汇报错误，不要继续。
2. 读取 `data/LATEST_CONTEXT.md`，确认 D、23 个标的的锚定日（锚定日列）与行情/情绪/特征。
3. 若 `predictions/YYYY/MM/<D>.json` 不存在，生成今天预测（UTF-8、无 BOM）：
   - 对 `config/targets.json` 全部 23 个 code 各给 1 条，不能多也不能少
   - `direction` 只能是 `up` 或 `down`；`prob` 是 0.5–0.95 的数字（方向置信度）
   - `ref_bar_date` 必须**逐字等于**上下文中该标的「锚定日」列（不同市场锚定日不同：A股/港股为 D 日，美股为最近一个已收盘交易日，加密为最近一个已完成 UTC 日）
   - `reason` ≤120 字：引用上下文中的数字（涨跌、涨跌家数、涨停/跌停、连板、成交额、5日/20日涨跌、波动率、20日线位置等）或锚定日及之前已公开的真实信息；禁止编造

### 输出 JSON 结构

```json
{
  "date": "YYYY-MM-DD",
  "generated_at": "YYYY-MM-DDTHH:MM:SS+0800",
  "model": "workbuddy",
  "prompt_version": "p2",
  "rules_version": "v2",
  "market_summary": "一句话（≤120 字）",
  "evidence_notes": [],
  "predictions": [
    {"target": "000300", "ref_bar_date": "2026-12-22", "direction": "up", "prob": 0.55, "reason": "……"},
    {"target": "NVDA", "ref_bar_date": "2026-12-21", "direction": "down", "prob": 0.56, "reason": "……"}
  ]
}
```

4. 锁定 + 结算 + 报告 + 推送：`& "C:\Python314\python.exe" "scripts\daily.py" --push`
   - 脚本负责：校验 schema 与锚定日 → 追加 `prev_hash/hash/locked_at` 锁定 → 用各标的锚定日之后第一根日线结算到期预测 → 重建 `index.html`、`daily/`、`weekly/`、`monthly/` → commit + push。
   - 报 `INVALID_PREDICTION` / `HASH_CHAIN_MISMATCH` / `GIT_PUSH_FAILED` 时：原样汇报错误，不要自行修改预测、快照、结果或规则文件。
   - 若输出 `GIT_NOTHING_TO_COMMIT`：今天非交易日或已执行过，直接结束。
5. 最终回复 3–6 行：RUN_DATE、四大市场代表标的预测摘要（各举 1–2 个）、今日结算 n 中 k、是否已推送 GitHub。

## 禁止事项

- 不修改 `RULES.md`、`config/targets.json`、`scripts/` 判分逻辑
- 不修改 `data/snapshots/`、已锁定预测文件、`data/results.jsonl`
- 不使用锚定日收盘之后才公开的信息；不编造新闻、数据或外部引用


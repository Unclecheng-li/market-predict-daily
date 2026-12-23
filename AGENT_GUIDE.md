# AGENT_GUIDE · 每日自动化执行手册（含模拟盘 v3）

> 面向前来接手的自动化 Agent。项目目录 `C:\Users\UncleC\WorkBuddy\2026-12-22-03-02-41\market-predict-daily`；Python 用 `C:\Python314\python.exe`（不要用 `~/.workbuddy/binaries` 里那个），命令走 PowerShell 工具，工作目录为项目根目录。

## 第 1 步：抓快照 + 执行已到期订单 + 查门禁（纯代码）

```powershell
& "C:\Python314\python.exe" "scripts\fetch.py"
& "C:\Python314\python.exe" "scripts\portfolio.py" pre
& "C:\Python314\python.exe" "scripts\portfolio.py" gate
```

- 记下 `fetch.py` 输出的 `RUN_DATE`；报错则停止并汇报。
- `portfolio.py pre` 执行已到期开盘订单、估值并生成 `portfolio/STATE_SUMMARY.md`（AI 调仓的唯一持仓依据）。
- `gate` 输出 `GATE=OPEN` 或 `GATE=CLOSED`：
  - **OPEN**（北京时间 16:00–18:30 工作日且当日 A 股收盘数据已入库）：才允许写新预测与调仓草稿。
  - **CLOSED**（半夜/盘中/节假日/周末）：**不要写新预测，也不要写调仓草稿**，直接跳到第 3 步结算并推送。

## 第 2 步（仅 GATE=OPEN）：写预测 + 写 AI 调仓草稿

先读 `data/LATEST_CONTEXT.md` 与 `portfolio/STATE_SUMMARY.md`。

1) 预测文件 `predictions/YYYY/MM/<RUN_DATE>.json`（若不存在）：
- 23 个标的各 1 条，`ref_bar_date` 逐字等于上下文「锚定日」列
- `direction` ∈ {up, down}，`prob` ∈ [0.5, 0.95]（方向置信度），`reason` ≤120 字（引用快照数字）
- 顶层：`date`、`generated_at`、`model="workbuddy"`、`prompt_version="p2"`、`rules_version="v2"`、`market_summary`、`evidence_notes=[]`

2) 调仓草稿 `portfolio/ai_drafts/YYYY/MM/<RUN_DATE>.json`（当日正式决策未存在时）：
- 对**全部 20 个可交易代码**给目标权重（指数 000300/000852/399006 不可交易，不要写）：
  - CNY（6）：518880、512200、688256、300308、688981、002230
  - HKD（4）：00700、09988、01810、03690
  - USD（10）：NVDA、MSFT、GOOGL、META、AMZN、AVGO、AMD、TSLA、BTC-USD、ETH-USD
- 单标的 ∈ [0, 0.2]；每个币种内部权重之和 ≤ 1.0（其余为现金）；不做空、不加杠杆

JSON 结构（数值仅为示例，20 个代码一个不少）：

```json
{
  "date": "RUN_DATE",
  "model": "workbuddy",
  "prompt_version": "tp1",
  "rules_version": "pt_v1",
  "summary": "一句话调仓思路（≤120字，引用具体数据）",
  "weights": {"518880": 0.05, "512200": 0.05, "688256": 0.0, "300308": 0.0, "688981": 0.0, "002230": 0.0, "00700": 0.1, "09988": 0.0, "01810": 0.0, "03690": 0.0, "NVDA": 0.1, "MSFT": 0.05, "GOOGL": 0.0, "META": 0.0, "AMZN": 0.0, "AVGO": 0.0, "AMD": 0.0, "TSLA": 0.0, "BTC-USD": 0.0, "ETH-USD": 0.0}
}
```

## 第 3 步：统一锁定、结算、出报告、推送

```powershell
& "C:\Python314\python.exe" "scripts\daily.py" --push
```

脚本顺序：先成交已到期旧订单 → 窗口内合成并锁定正式组合决策（含 signal_bot 与首日 buy_hold 基准）→ 再成交估值 → 锁预测并结算 → 重建预测与模拟盘页面 → commit & push。

## 第 4 步：汇报

- `GIT_NOTHING_TO_COMMIT`：今天已跑过或非交易日无事发生，简短说明。
- 报错（`HASH_CHAIN_MISMATCH` / `PORTFOLIO_HASH_CHAIN_MISMATCH` / `GIT_*`）：原样汇报，不改文件。
- 正常：4–7 行汇报 RUN_DATE、GATE、预测代表标的摘要、调仓思路一句话、模拟盘三账户净值与新成交笔数、是否已推送。

## 禁止事项

- 禁止使用 `--force-window`（仅限人工离线测试）
- 禁止修改 `RULES.md`、`RULES_PORTFOLIO.md`、`config/`、`scripts/`、`portfolio/decisions/`、`portfolio/ledger.jsonl`、`portfolio/nav.jsonl`、`data/snapshots/`、`data/results.jsonl` 及任何已锁定文件
- 禁止使用各标的 `ref_bar_date` 收盘之后才公开的信息

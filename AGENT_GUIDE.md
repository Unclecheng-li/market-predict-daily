# AGENT_GUIDE · 每日自动化执行手册

> 面向前来接手的自动化 Agent。项目目录 `C:\Users\UncleC\WorkBuddy\2026-12-22-03-02-41\market-predict-daily`；Python 用系统解释器 `C:\Python314\python.exe`（不要用 `~/.workbuddy/binaries` 里那个，已损坏），命令走 PowerShell 工具。

## 步骤

1. 抓快照：`& "C:\Python314\python.exe" "scripts\fetch.py"`（cwd 为项目根目录）。
   - 产出 `data/snapshots/<D>.json`（已存在则保留不改）与 `data/LATEST_CONTEXT.md`。
   - 记下输出里的 `SNAPSHOT_DATE=<D>`；若命令报错，直接汇报错误，不要继续。
2. 读取 `data/LATEST_CONTEXT.md`，确认锚定日期 D 与 7 个标的的行情/情绪/特征。
3. 若 `predictions/YYYY/MM/<D>.json` 不存在，生成今天的预测文件（UTF-8、无 BOM）：
   - 对 `config/targets.json` 中全部 7 个 code 各给 1 条，不能多也不能少
   - `direction` 只能是 `up` 或 `down`
   - `prob` 为 0.5–0.95 的数字，表示「方向判断正确」的自评概率（看涨=收涨概率；看跌=下跌概率）
   - `reason` ≤120 字：只引用 `LATEST_CONTEXT.md` 里的数字，或日期 ≤D 的公开事实；禁止编造新闻与数据
   - `market_summary` 一句话（≤120 字）；`evidence_notes` 可选（≤3 条，须真实，失败可省略）
   - `model` 填 `"workbuddy"`，`prompt_version` 填 `"p1"`，`rules_version` 填 `"v1"`

   ```json
   {
     "date": "YYYY-MM-DD",
     "generated_at": "YYYY-MM-DDTHH:MM:SS+0800",
     "model": "workbuddy",
     "prompt_version": "p1",
     "rules_version": "v1",
     "market_summary": "……",
     "evidence_notes": [],
     "predictions": [
       {"target": "000300", "direction": "up", "prob": 0.55, "reason": "……"}
     ]
   }
   ```

   - 用 Write 工具写入；若文件已存在（含 `hash` 字段），**禁止重写**。
4. 锁定 + 结算 + 报告 + 推送：`& "C:\Python314\python.exe" "scripts\daily.py" --push`
   - 该脚本负责：校验预测 schema → 追加 `prev_hash/hash/locked_at` 完成锁定 → 用下一交易日收盘结算到期预测 → 重建 `index.html`、`daily/`、`weekly/`、`monthly/` → `git commit` + `git push`。
   - 输出 `HASH_CHAIN_MISMATCH` / `INVALID_PREDICTION` / `GIT_PUSH_FAILED` 时：原样汇报，不要自行改预测文件、结算文件或规则。
5. 若输出 `GIT_NOTHING_TO_COMMIT`（非交易日或当天已跑过），说明今天无事发生，直接结束。
6. 最终回复 3–6 行：锚定日期 D、各标的预测方向与置信度摘要（一行带过）、今日结算 n 中 k、是否已推送 GitHub。

## 禁止事项

- 不修改 `RULES.md`、`config/targets.json`、`scripts/` 判分逻辑
- 不修改 `data/snapshots/` 与已锁定预测文件
- 不手改 `data/results.jsonl`
- 不用未来数据、不预测 D 日之后已发生的事（运行时间应在 D 日收盘后）

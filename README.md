# 市场预测日报

每天盘后让 AI 对固定标的池锁定下一交易日的涨跌方向与概率，次日用行情数据自动记分。累计命中率、概率校准与三条基线同屏公开，预测写入即锁定、不可回溯修改。

在线看板：<https://unclecheng-li.github.io/market-predict-daily/>

## 预测标的（固定池）

| 标的 | 代码 | 分类 | 平盘阈值 |
|---|---|---|---|
| 沪深300 | 000300 | 指数 | ±0.3% |
| 中证1000 | 000852 | 指数 | ±0.3% |
| 黄金ETF华安 | 518880 | 黄金 | ±0.3% |
| 寒武纪 | 688256 | AI算力 | ±0.5% |
| 中际旭创 | 300308 | AI硬件 | ±0.5% |
| 中芯国际 | 688981 | 科技/半导体 | ±0.5% |
| 房地产ETF南方 | 512200 | 房地产 | ±0.5% |

## 怎么记分

- 预测：D 日收盘后，对每个标的给出 `direction`（up/down）与 `prob`（方向置信度 0.5–0.95）
- 结算：`ret = close(D+1) / close(D) − 1`；超出阈值记涨/跌，阈值内记平盘（不计分）
- 指标：命中率、Brier score（概率校准）、按置信度分桶的校准表
- 基线：常数看涨、动量延续，与 AI 在**同一批非平盘样本**上比较
- 完整规则见 [RULES.md](RULES.md)

## 每日流程

1. 16:05（交易日）WorkBuddy 定时任务触发
2. `scripts/fetch.py` 抓取行情快照与市场宽度（腾讯行情、新浪涨跌统计、东财涨停池）
3. Agent 读取 `data/LATEST_CONTEXT.md`，生成当日预测 JSON
4. `scripts/daily.py --push` 校验并锁定预测（sha256 哈希链）→ 结算到期预测 → 重建全部 HTML → commit & push
5. GitHub Pages 自动更新

## 项目结构

```
market-predict-daily/
├── index.html                  # 首页：累计战绩、校准、存档
├── daily/2026-12-21.html       # 日结页（按交易日命名）
├── weekly/2026-W52.html        # 周结（日结聚合）
├── monthly/2026-12.html        # 月结（日结聚合）
├── assets/style.css            # 公共样式（暗色 + 红橙强调）
├── config/targets.json         # 固定标的池与平盘阈值
├── predictions/YYYY/MM/D.json  # 锁定预测（含 prev_hash / hash / locked_at）
├── data/snapshots/D.json       # 当日行情快照（写入后不可覆盖）
├── data/results.jsonl          # 结算记录（只追加）
├── data/LATEST_CONTEXT.md      # 给预测 Agent 的上下文摘要
├── scripts/                    # fetch / daily / reports / pages / common
├── RULES.md                    # 判分合同
└── AGENT_GUIDE.md              # 自动化执行手册
```

## 本地手动运行

```bash
python scripts/fetch.py      # 抓快照 + 生成上下文
# 由 AI 或人按 AGENT_GUIDE 写 predictions/YYYY/MM/<D>.json
python scripts/daily.py      # 锁定 + 结算 + 重建报告
python scripts/daily.py --push   # 追加 commit & push
```

依赖：仅 Python 3 标准库，无需安装第三方包。数据源为腾讯行情、新浪/东方财富公开接口，若某源临时限流会自动降级并在快照中标注。

## 免责声明

本项目所有预测均为公开数据驱动的自动化实验记录，不构成投资建议。市场有风险，投资需谨慎。过往表现不预示未来收益。


# 市场预测日报

每天盘后让 AI 对固定标的池（A 股 / 港股 / 美股 / 加密共 23 个）锁定各自下一交易日的涨跌方向与概率，次日用各市场行情数据自动记分。累计命中率、概率校准与基线对比全站公开，预测写入即锁定、不可回溯修改。

在线看板：<https://unclecheng-li.github.io/market-predict-daily/>

> 规则版本：预测当前 **v2**（2026-12-22 起，23 标的跨市场；首条 12-21 为 v1 按原口径结算）。模拟盘规则 **`pt_v1`**（见 [RULES_PORTFOLIO.md](RULES_PORTFOLIO.md)）。

## 模拟盘（AI 模拟炒股）

看板入口：<https://unclecheng-li.github.io/market-predict-daily/portfolio/>（含净值曲线、三账户对比、本币子账本、当前持仓、日结/周结/月结与全部成交流水）。

- **三账户对照**：`ai_free`（AI 自由给目标权重）、`signal_bot`（代码机械跟随预测：up 给 10%、down 给 0）、`buy_hold`（首日等权买入后不动）
- **可交易 20 标的**：预测池去掉 3 个指数；分 CNY / HKD / USD 三个独立本币子账本核算，展示总净值按固定参考汇率加总（不把汇率波动算成炒股收益）
- **成交防前视**：AI 只给目标权重 → 代码在该标的锚定日后第一根日线**开盘价**成交，扣滑点与佣金/税费（参数冻结在 `config/portfolio.json` 并公示）
- **约束**：A股整手 100（ETF 100 份）、港股按手数配置、A股个股开盘涨停不买/跌停不卖（当日作废不补单）、不做空不加杠杆
- **账本不可篡改**：决策文件哈希链锁定；持仓与现金完全由只追加的 `portfolio/ledger.jsonl` 重放；估值写 `nav.jsonl`
- **执行窗口门禁**：只有北京时间 16:00–18:30 工作日且当日 A 股收盘数据入库才生成新预测与新调仓；非窗口触发只做结算与估值（避免半夜触发造成锚定错位）

## 预测标的（固定 23 个）

| 市场 | 标的 |
|---|---|
| A 股（9） | 沪深300 000300、中证1000 000852、创业板指 399006、黄金ETF华安 518880、房地产ETF南方 512200、寒武纪 688256、中际旭创 300308、中芯国际 688981、科大讯飞 002230 |
| 港股（4） | 腾讯控股 00700、阿里巴巴-W 09988、小米集团-W 01810、美团-W 03690 |
| 美股（8） | 英伟达 NVDA、微软 MSFT、Alphabet GOOGL、Meta META、亚马逊 AMZN、博通 AVGO、AMD、特斯拉 TSLA |
| 加密（2） | 比特币 BTC-USD、以太坊 ETH-USD |

未平盘阈值：A股指数/ETF ±0.3%、A股个股 ±0.5%、港股 ±0.8%、美股 ±0.8%、加密 ±1.0%。

注：Anthropic 与字节跳动未上市，无公开连续行情、无法客观结算，故不纳入；分别由 AMZN/GOOGL（Anthropic 股东）与港股互联网标的间接观察。

## 怎么记分

- 每个标的以各自市场「最新已完成交易日」bar_date 为锚（A股/港股=当日收盘；美股=最近已收盘交易日；加密=最近已完成 UTC 日线）
- 预测：`direction`（up/down）+ `prob`（方向置信度 0.5–0.95）+ `ref_bar_date`
- 结算：`ret = close(锚定日后第一根日线) / close(锚定日) − 1`；阈值内记平盘（不计分）
- 指标：命中率、Brier score、按隐含 P(收涨) 分桶的校准表；基线 = 常数看涨、动量延续

## 每日流程

1. 16:30（交易日）WorkBuddy 定时任务触发（A 股已收盘、港股收市竞价已结束、美股取上一收盘、加密取上一 UTC 日线）
2. `scripts/fetch.py` 抓取：腾讯行情（A股/港股）、Yahoo Finance（美股/加密）、新浪/东财全 A 宽度、东财涨停池
3. Agent 读取 `data/LATEST_CONTEXT.md`，生成 23 条预测 JSON（含 `ref_bar_date`）
4. `scripts/daily.py --push` 校验锁定（sha256 哈希链）→ 结算到期预测 → 重建全部 HTML → commit & push
5. GitHub Pages 自动更新

## 项目结构

```
market-predict-daily/
├── index.html                  # 首页：累计战绩、校准、分标的、存档
├── daily/YYYY-MM-DD.html       # 日结页（按 run_date 命名）
├── weekly/YYYY-Www.html        # 周结（日结聚合）
├── monthly/YYYY-MM.html        # 月结（日结聚合）
├── assets/style.css            # 公共样式（暗色 + 红橙强调）
├── config/targets.json         # 23 个固定标的、市场/数据源/阈值
├── predictions/YYYY/MM/D.json  # 锁定预测（prev_hash / hash / locked_at）
├── data/snapshots/D.json       # 当日多市场快照（含 recent 10 根日线，写入后不可覆盖）
├── data/results.jsonl          # 结算记录（只追加）
├── scripts/                    # fetch / daily / reports / pages / common
├── RULES.md                    # 判分合同
└── AGENT_GUIDE.md              # 自动化执行手册
```

## 本地手动运行

```bash
python scripts/fetch.py        # 抓快照 + 生成上下文
# 由 AI 或人按 AGENT_GUIDE 写 predictions/YYYY/MM/<RUN_DATE>.json
python scripts/daily.py        # 锁定 + 结算 + 重建报告
python scripts/daily.py --push # 追加 commit & push
```

依赖：仅 Python 3 标准库。任一数据源临时限流会自动回退或标注，不会静默编造。

## 免责声明

本项目所有预测均为公开数据驱动的自动化实验记录，不构成投资建议。市场有风险，投资需谨慎。过往表现不预示未来收益。


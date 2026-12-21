# -*- coding: utf-8 -*-
"""Fetch daily market snapshot + human-readable context digest.

Data source: Eastmoney public quote endpoints (no API key, stdlib only).
Output:
  data/snapshots/<latest_trading_date>.json   (immutable evidence snapshot)
  data/LATEST_CONTEXT.md                      (digest for the predicting agent)
"""
import json
import math
import statistics
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from common import (
    load_cfg, target_map, snapshot_path, read_json, write_json, write_text,
    list_snapshot_dates, load_snapshot, load_results, summarize, now_iso, p,
)

HDR = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
    "Referer": "https://quote.eastmoney.com/",
}
BREADTH_FS = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23"


def http_json(url, retries=3, timeout=15):
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers=HDR)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8", "ignore"))
        except Exception as e:  # noqa
            last = e
            time.sleep(1.2 * (i + 1))
    raise RuntimeError("http failed: %s -> %r" % (url[:90], last))


def fetch_bars(secid, lmt=90):
    """Tencent kline (qfq), returns list of [date, open, close, high, low, volume]."""
    sym = ("sh" if secid.startswith("1.") else "sz") + secid.split(".", 1)[1]
    url = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=%s,day,,,%d,qfq" % (sym, lmt)
    d = http_json(url)["data"][sym]
    rows = d.get("qfqday") or d.get("day") or []
    bars = []
    for a in rows:
        bars.append({
            "date": a[0], "open": float(a[1]), "close": float(a[2]),
            "high": float(a[3]), "low": float(a[4]),
            "volume": float(a[5]), "amount": None,
        })
    name = ((d.get("qt") or {}).get(sym) or [None, ""])[1] if isinstance(d.get("qt"), dict) else ""
    return {"name": name or sym, "code": secid.split(".", 1)[1], "bars": bars}


def _features(bars):
    closes = [b["close"] for b in bars]
    amts = [b["amount"] for b in bars]
    rets = [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes))]

    def back(n):
        return closes[-1] / closes[-1 - n] - 1 if len(closes) > n else None

    ma5 = sum(closes[-5:]) / 5 if len(closes) >= 5 else None
    ma20 = sum(closes[-20:]) / 20 if len(closes) >= 20 else None
    vol20 = None
    if len(rets) >= 21:
        vol20 = statistics.stdev(rets[-21:-1]) * math.sqrt(252)
    amt_ratio = None
    if all(a is not None for a in amts[-6:]) and len(amts) >= 6 and sum(amts[-6:-1]) > 0:
        amt_ratio = amts[-1] / (sum(amts[-6:-1]) / 5)
    return {
        "ret_1": rets[-1] if rets else None,
        "ret_5": back(5),
        "ret_20": back(20),
        "vol_20": vol20,
        "ma5": ma5,
        "ma20": ma20,
        "above_ma20": (closes[-1] > ma20) if ma20 else None,
        "dist_ma20": (closes[-1] / ma20 - 1) if ma20 else None,
        "amount_ratio_5": amt_ratio,
    }


def fetch_breadth_all():
    """All-A breadth via paginated clist (pz capped at 100)."""
    first = http_json(
        "https://push2.eastmoney.com/api/qt/clist/get?pn=1&pz=100&po=1&np=1&fltt=2&invt=2"
        "&fid=f3&fs=%s&fields=f3,f6,f12" % BREADTH_FS
    )["data"]
    total = int(first["total"])
    pages = max(1, math.ceil(total / 100))
    items = list(first["diff"])

    def page(pn):
        u = (
            "https://push2.eastmoney.com/api/qt/clist/get?pn=%d&pz=100&po=1&np=1&fltt=2&invt=2"
            "&fid=f3&fs=%s&fields=f3,f6,f12" % (pn, BREADTH_FS)
        )
        return http_json(u)["data"]["diff"] or []

    if pages > 1:
        with ThreadPoolExecutor(max_workers=8) as ex:
            for chunk in ex.map(page, range(2, pages + 1)):
                items.extend(chunk)

    up = down = flat = limit_up = limit_down = 0
    total_amount = 0.0
    for it in items:
        pct = it.get("f3")
        amt = it.get("f6")
        if not isinstance(amt, (int, float)):
            amt = 0
        if not isinstance(pct, (int, float)):
            continue
        total_amount += amt
        if pct > 0:
            up += 1
        elif pct < 0:
            down += 1
        else:
            flat += 1
        if pct >= 9.8:
            limit_up += 1
        if pct <= -9.8:
            limit_down += 1
    return {
        "total": len(items),
        "up": up, "down": down, "flat": flat,
        "limit_up_approx": limit_up, "limit_down_approx": limit_down,
        "total_amount": round(total_amount, 2),
    }


def fetch_breadth_sina():
    """Fallback breadth: Sina hs_a market center (100 per page)."""
    base = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center."
    hdr = {"User-Agent": HDR["User-Agent"], "Referer": "https://finance.sina.com.cn/"}

    def sget(url):
        req = urllib.request.Request(url, headers=hdr)
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.read().decode("gbk", "ignore")

    total = int(sget(base + "getHQNodeStockCount?node=hs_a").strip().strip('"'))
    pages = max(1, math.ceil(total / 100))

    def page(pn):
        u = base + "getHQNodeData?page=%d&num=100&sort=changepercent&asc=0&node=hs_a" % pn
        return json.loads(sget(u)) or []

    items = []
    with ThreadPoolExecutor(max_workers=4) as ex:
        for chunk in ex.map(page, range(1, pages + 1)):
            items.extend(chunk)
    up = down = flat = lu = ld = 0
    total_amount = 0.0
    for it in items:
        try:
            pct = float(it.get("changepercent"))
        except (TypeError, ValueError):
            continue
        try:
            total_amount += float(it.get("amount") or 0)
        except (TypeError, ValueError):
            pass
        if pct > 0:
            up += 1
        elif pct < 0:
            down += 1
        else:
            flat += 1
        if pct >= 9.8:
            lu += 1
        if pct <= -9.8:
            ld += 1
    return {"total": len(items), "up": up, "down": down, "flat": flat,
            "limit_up_approx": lu, "limit_down_approx": ld,
            "total_amount": round(total_amount, 2), "source": "sina"}


def fetch_zt_pool(date_str):
    """Authoritative limit-up / limit-down pool + max streak."""
    d = date_str.replace("-", "")
    out = {"qdate": None, "zt": None, "dt": None, "max_streak": None}
    try:
        z = http_json(
            "https://push2ex.eastmoney.com/getTopicZTPool?ut=7eea3edcaed734bea9cbfc24409ed989"
            "&dpt=wz.ztzt&Pageindex=0&pagesize=300&sort=fbt:asc&date=%s" % d
        )
        data = z.get("data") or {}
        out["qdate"] = data.get("qdate")
        out["zt"] = data.get("tc")
        pool = data.get("pool") or []
        streaks = [it.get("lbc") for it in pool if isinstance(it.get("lbc"), (int, float))]
        out["max_streak"] = max(streaks) if streaks else (0 if not pool else None)
    except Exception as e:  # noqa
        out["zt_error"] = repr(e)[:120]
    try:
        t = http_json(
            "https://push2ex.eastmoney.com/getTopicDTPool?ut=7eea3edcaed734bea9cbfc24409ed989"
            "&dpt=wz.ztzt&Pageindex=0&pagesize=300&sort=fund:asc&date=%s" % d
        )
        data = t.get("data") or {}
        out["dt"] = data.get("tc")
    except Exception as e:  # noqa
        out["dt_error"] = repr(e)[:120]
    return out


def build_snapshot():
    cfg = load_cfg()
    tmap = target_map(cfg)

    fetched = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = {t["code"]: ex.submit(fetch_bars, t["secid"]) for t in cfg["targets"]}
        for code, fut in futs.items():
            fetched[code] = fut.result()

    dates = [v["bars"][-1]["date"] for v in fetched.values() if v["bars"]]
    snap_date = max(dates)
    if min(dates) != snap_date:
        print("WARN: targets have different last dates: %s" % dates)

    targets = {}
    for code, v in fetched.items():
        bars = [b for b in v["bars"] if b["date"] <= snap_date]
        last = bars[-1]
        prev = bars[-2] if len(bars) >= 2 else None
        pct = (last["close"] / prev["close"] - 1) if prev else None
        targets[code] = {
            "code": code,
            "secid": tmap[code]["secid"],
            "name": tmap[code]["name"],
            "api_name": v["name"],
            "category": tmap[code]["category"],
            "date": last["date"],
            "close": last["close"],
            "pct": pct,
            "open": last["open"], "high": last["high"], "low": last["low"],
            "volume": last["volume"], "amount": last["amount"],
            "features": _features(bars),
        }

    breadth = None
    try:
        breadth = fetch_breadth_all()
        breadth["source"] = "eastmoney"
    except Exception as e1:  # noqa
        print("WARN em breadth failed: %r" % (e1,))
        try:
            breadth = fetch_breadth_sina()
        except Exception as e2:  # noqa
            print("WARN sina breadth failed: %r" % (e2,))
    zt = fetch_zt_pool(snap_date)
    if isinstance(zt.get("qdate"), int) and str(zt["qdate"]) != snap_date.replace("-", ""):
        zt["note"] = "qdate mismatch: pool may reflect a different date"

    snapshot = {
        "date": snap_date,
        "fetched_at": now_iso(),
        "source": "eastmoney-public",
        "breadth": breadth,
        "limit_pool": zt,
        "targets": targets,
    }
    return snapshot


def fmt_pct(x, digits=2, sign=True):
    if x is None:
        return "—"
    return (("%+." if sign else "%.") + str(digits) + "f%%") % (x * 100)


def fmt_amount(x):
    if x is None:
        return "—"
    if x >= 1e8:
        return "%.2f 亿" % (x / 1e8)
    return "%.0f 万" % (x / 1e4)


def write_context(snapshot, cfg):
    d = snapshot["date"]
    b = snapshot["breadth"]
    zt = snapshot["limit_pool"]
    lines = []
    lines.append("# 预测上下文 · %s" % d)
    lines.append("")
    lines.append("数据源：腾讯行情（日K前复权）、新浪/东方财富全A涨跌统计、东方财富涨停池；锚定日期 D = %s（D 日收盘数据，用于预测下一交易日 D+1 收盘方向）。" % d)
    lines.append("")
    lines.append("## 全 A 市场宽度（情绪面）")
    if b:
        lines.append("* 上涨 %d 家 / 下跌 %d 家 / 平盘 %d 家（样本 %d 只，来源 %s）" % (b["up"], b["down"], b["flat"], b["total"], b.get("source", "")))
        lines.append("* 涨停 %s 家 / 跌停 %s 家（涨停池来源：东方财富涨停池，qdate=%s）；近似统计：涨幅≥9.8%% 共 %d 家，跌幅≤-9.8%% 共 %d 家" % (
            zt.get("zt"), zt.get("dt"), zt.get("qdate"), b["limit_up_approx"], b["limit_down_approx"]))
        if zt.get("max_streak") is not None:
            lines.append("* 最高连板高度：%s 板" % zt["max_streak"])
        lines.append("* 两市总成交额（样本合计）：%s" % fmt_amount(b["total_amount"]))
    else:
        lines.append("* 今日宽度数据抓取失败（数据源限流），仅有涨停池：涨停 %s / 跌停 %s" % (zt.get("zt"), zt.get("dt")))
    lines.append("")
    lines.append("## 标的行情与特征（D 日收盘）")
    lines.append("| 标的 | 代码 | 分类 | 收盘 | 当日 | 近5日 | 近20日 | 20日年化波动 | 距20日均线 | 站上20日线 | 成交额 | 成交额/前5日均 |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for t in cfg["targets"]:
        x = snapshot["targets"][t["code"]]
        f = x["features"]
        lines.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
            t["name"], t["code"], t["category"],
            ("%.3f" % x["close"]) if x["close"] < 100 else ("%.2f" % x["close"]),
            fmt_pct(x.get("pct")),
            fmt_pct(f.get("ret_5")), fmt_pct(f.get("ret_20")),
            ("%.1f%%" % (f["vol_20"] * 100)) if f.get("vol_20") is not None else "—",
            fmt_pct(f.get("dist_ma20")),
            "是" if f.get("above_ma20") else ("否" if f.get("above_ma20") is not None else "—"),
            fmt_amount(x.get("amount")),
            ("%.2f" % f["amount_ratio_5"]) if f.get("amount_ratio_5") is not None else "—",
        ))
    lines.append("")
    lines.append("## 历史战绩（截至上次结算）")
    res = load_results()
    if res:
        s = summarize(res, cfg)["overall"]
        lines.append("* 已结算 %d 条（平盘不计 %d 条）：AI 命中率 %s ｜ 常数看涨基线 %s ｜ 动量基线 %s ｜ Brier %s" % (
            s["n"], s["void"], fmt_pct(s["acc"], 1, False), fmt_pct(s["acc_always_up"], 1, False),
            fmt_pct(s["acc_momentum"], 1, False),
            ("%.4f" % s["brier"]) if s["brier"] is not None else "—"))
    else:
        lines.append("* 尚无已结算记录（首日）。")
    lines.append("")
    lines.append("## 预测任务")
    lines.append("* 对下列 %d 个标的逐一给出下一交易日（D+1 收盘相对 D 日收盘）方向与概率：%s" % (
        len(cfg["targets"]), "、".join("%s(%s)" % (t["name"], t["code"]) for t in cfg["targets"])))
    lines.append("* 输出文件：predictions/%s/%s/%s.json（严格按 AGENT_GUIDE.md 的 schema，已存在则不要改写）" % (d[:4], d[5:7], d))
    lines.append("* 判分阈值（事先固定）：指数/ETF ±%.1f%%，个股 ±%.1f%%；落在此区间记平盘（void，不计命中率）" % (
        cfg["targets"][0]["threshold"] * 100, max(t["threshold"] for t in cfg["targets"]) * 100))
    lines.append("")
    write_text(p("data", "LATEST_CONTEXT.md"), "\n".join(lines) + "\n")


def main():
    cfg = load_cfg()
    path_before = set(list_snapshot_dates())
    snapshot = build_snapshot()
    d = snapshot["date"]
    existing = read_json(snapshot_path(d))
    created = existing is None
    if created:
        write_json(snapshot_path(d), snapshot)
    else:
        snapshot = existing
        print("SNAPSHOT_EXISTS_KEPT_IMMUTABLE")
    write_context(snapshot, cfg)
    print("SNAPSHOT_DATE=%s NEW=%s TARGETS=%d" % (d, int(created), len(snapshot["targets"])))
    print("SNAPSHOT_PATH=data/snapshots/%s.json" % d)
    print("CONTEXT_PATH=data/LATEST_CONTEXT.md")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa
        print("FETCH_FAILED: %r" % (e,))
        sys.exit(1)

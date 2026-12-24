# -*- coding: utf-8 -*-
"""Fetch multi-market daily snapshot + context digest (v2)."""
import json
import math
import statistics
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from common import (
    load_cfg, target_map, snapshot_path, read_json, write_json, write_text,
    load_snapshot, load_results, summarize, now_iso, p, CN_TZ,
    canonical as C_canonical,
)

HDR = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36",
    "Referer": "https://quote.eastmoney.com/",
}
SINA_HDR = {
    "User-Agent": HDR["User-Agent"],
    "Referer": "https://finance.sina.com.cn/",
}
BREADTH_FS = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23"


def http_json(url, retries=2, timeout=18, headers=None):
    last = None
    hdrs = dict(headers or HDR)
    hdrs["Cache-Control"] = "no-cache"
    hdrs["Pragma"] = "no-cache"
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers=hdrs)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8", "ignore"))
        except Exception as e:  # noqa
            last = e
            time.sleep(1.0 * (i + 1))
    raise RuntimeError("http failed %s %r" % (url[:80], last))


def _tencent_bars(symbol, n=90):
    url = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=%s,day,,,%d,qfq" % (symbol, n)
    d = http_json(url)["data"][symbol]
    rows = d.get("qfqday") or d.get("day") or []
    bars = []
    for a in rows:
        if len(a) < 6:
            continue
        close = float(a[2])
        if close <= 0:
            continue
        bars.append({"date": a[0], "open": float(a[1]), "close": close,
                     "high": float(a[3]), "low": float(a[4]), "volume": float(a[5]), "amount": None})
    return bars


def _pick(lst, i, default):
    if i < len(lst) and lst[i] is not None:
        return float(lst[i])
    return default


def _yahoo_bars(symbol, rng="6mo"):
    url = "https://query1.finance.yahoo.com/v8/finance/chart/%s?range=%s&interval=1d" % (symbol, rng)
    d = http_json(url)["chart"]["result"][0]
    ts = d.get("timestamp") or []
    q = (d.get("indicators") or {}).get("quote", [{}])[0]
    closes = q.get("close") or []
    opens = q.get("open") or []
    highs = q.get("high") or []
    lows = q.get("low") or []
    vols = q.get("volume") or []
    bars = []
    for i, t in enumerate(ts):
        c = closes[i] if i < len(closes) else None
        if c is None:
            continue
        dt = datetime.fromtimestamp(int(t), timezone.utc).strftime("%Y-%m-%d")
        bars.append({"date": dt, "open": _pick(opens, i, float(c)), "close": float(c),
                     "high": _pick(highs, i, float(c)), "low": _pick(lows, i, float(c)),
                     "volume": _pick(vols, i, 0.0), "amount": None})
    return bars


def _finalize_bars(bars, market):
    now_utc = datetime.now(timezone.utc)
    utc_today = now_utc.strftime("%Y-%m-%d")
    mins = now_utc.hour * 60 + now_utc.minute
    out = []
    for b in bars:
        if b["close"] is None or b["close"] <= 0:
            continue
        if market == "crypto" and b["date"] >= utc_today:
            continue
        if market == "us":
            if b["date"] > utc_today:
                continue
            if b["date"] == utc_today and mins < 21 * 60 + 15:
                continue
        out.append(b)
    out.sort(key=lambda b: b["date"])
    dedup = {}
    for b in out:
        dedup[b["date"]] = b
    return [dedup[d] for d in sorted(dedup)]


def _features(bars):
    closes = [b["close"] for b in bars]
    rets = [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes))]

    def back(n):
        return closes[-1] / closes[-1 - n] - 1 if len(closes) > n else None

    ma20 = sum(closes[-20:]) / 20 if len(closes) >= 20 else None
    vol20 = statistics.stdev(rets[-21:-1]) * math.sqrt(252) if len(rets) >= 21 else None
    return {
        "ret_1": rets[-1] if rets else None,
        "ret_5": back(5),
        "ret_20": back(20),
        "vol_20": vol20,
        "ma5": sum(closes[-5:]) / 5 if len(closes) >= 5 else None,
        "ma20": ma20,
        "above_ma20": (closes[-1] > ma20) if ma20 else None,
        "dist_ma20": (closes[-1] / ma20 - 1) if ma20 else None,
    }


def fetch_breadth_em():
    base = "https://push2.eastmoney.com/api/qt/clist/get?po=1&np=1&fltt=2&invt=2"
    first = http_json(base + "&pn=1&pz=100&fid=f3&fs=%s&fields=f3,f6,f12" % BREADTH_FS)["data"]
    total = int(first["total"])
    pages = max(1, math.ceil(total / 100))
    items = list(first["diff"])

    def page(pn):
        u = base + "&pn=%d&pz=100&fid=f3&fs=%s&fields=f3,f6,f12" % (pn, BREADTH_FS)
        return http_json(u)["data"]["diff"] or []

    if pages > 1:
        with ThreadPoolExecutor(max_workers=4) as ex:
            for chunk in ex.map(page, range(2, pages + 1)):
                items.extend(chunk)
    return _agg_breadth(items, "eastmoney")


def _agg_breadth(items, source):
    up = down = flat = lu = ld = 0
    total_amount = 0.0
    for it in items:
        try:
            pct = float(it.get("f3") if source == "eastmoney" else it.get("changepercent"))
        except (TypeError, ValueError):
            continue
        try:
            total_amount += float(it.get("f6") if source == "eastmoney" else (it.get("amount") or 0))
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
            "total_amount": round(total_amount, 2), "source": source}


def fetch_breadth_sina():
    base = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center."

    def sget(url):
        last = None
        for i in range(4):
            try:
                req = urllib.request.Request(url, headers=SINA_HDR)
                with urllib.request.urlopen(req, timeout=15) as r:
                    txt = r.read().decode("gbk", "ignore")
                if txt and txt.strip():
                    return txt
                last = RuntimeError("empty sina body")
            except Exception as e:  # noqa
                last = e
            time.sleep(1.2 * (i + 1))
        raise last

    total = int(sget(base + "getHQNodeStockCount?node=hs_a").strip().strip('"'))
    pages = max(1, math.ceil(total / 100))

    def page(pn):
        u = base + "getHQNodeData?page=%d&num=100&sort=changepercent&asc=0&node=hs_a" % pn
        return json.loads(sget(u)) or []

    items = []
    with ThreadPoolExecutor(max_workers=2) as ex:
        for chunk in ex.map(page, range(1, pages + 1)):
            items.extend(chunk)
    return _agg_breadth(items, "sina")


def fetch_zt_pool(date_str):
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
        out["zt_error"] = repr(e)[:80]
    try:
        t = http_json(
            "https://push2ex.eastmoney.com/getTopicDTPool?ut=7eea3edcaed734bea9cbfc24409ed989"
            "&dpt=wz.ztzt&Pageindex=0&pagesize=300&sort=fund:asc&date=%s" % d
        )
        out["dt"] = (t.get("data") or {}).get("tc")
    except Exception as e:  # noqa
        out["dt_error"] = repr(e)[:80]
    return out


def fetch_target(t, attempts=2):
    err = None
    for _ in range(attempts):
        try:
            if t["source"] == "tencent":
                bars = _tencent_bars(t["symbol"])
            else:
                bars = _yahoo_bars(t["symbol"])
            bars = _finalize_bars(bars, t["market"])
            if len(bars) < 6:
                raise RuntimeError("too few bars: %d" % len(bars))
            last, prev = bars[-1], bars[-2]
            return {
                "code": t["code"], "name": t["name"], "category": t["category"],
                "market": t["market"], "threshold": t["threshold"],
                "bar_date": last["date"], "close": last["close"],
                "pct": last["close"] / prev["close"] - 1,
                "open": last["open"], "high": last["high"], "low": last["low"],
                "volume": last["volume"], "amount": last["amount"],
                "features": _features(bars),
                "recent": [[b["date"], b["open"], b["close"]] for b in bars[-10:]],
            }
        except Exception as e:  # noqa
            err = e
            time.sleep(1.0)
    raise RuntimeError("target %s failed: %r" % (t["code"], err))


def build_snapshot():
    cfg = load_cfg()
    fetched_wall = datetime.now(CN_TZ).strftime("%Y-%m-%d %H:%M:%S")
    targets = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {t["code"]: ex.submit(fetch_target, t) for t in cfg["targets"]}
        for code, fut in futs.items():
            targets[code] = fut.result()
    breadth = None
    try:
        breadth = fetch_breadth_em()
        breadth["source"] = "eastmoney"
    except Exception as e1:  # noqa
        print("WARN em breadth: %r" % (e1,))
        try:
            breadth = fetch_breadth_sina()
        except Exception as e2:  # noqa
            print("WARN sina breadth: %r" % (e2,))
    cn_bar = targets[cfg["targets"][0]["code"]]["bar_date"]
    zt = fetch_zt_pool(cn_bar)
    if isinstance(zt.get("qdate"), int) and str(zt["qdate"]) != cn_bar.replace("-", ""):
        zt["note"] = "qdate mismatch"
    return {"run_date": cn_bar, "fetched_at": now_iso(), "fetched_wall_bj": fetched_wall,
            "source": "tencent+yahoo+eastmoney/sina",
            "breadth": breadth, "limit_pool": zt, "targets": targets}


def _row3(row, default_open=None):
    if len(row) >= 3:
        return [row[0], row[1], row[2]]
    return [row[0], default_open, row[1]]


def merge_snapshot(existing, new):
    """Merge recent bars first-seen (never alter previously stored bars), update anchor fields."""
    out = json.loads(json.dumps(new))
    out["revised_from_fetched_at"] = existing.get("fetched_at")
    if out.get("breadth") is None and existing.get("breadth") is not None:
        out["breadth"] = existing["breadth"]
        out["limit_pool"] = existing.get("limit_pool")
    old_targets = existing.get("targets") or {}
    for code, t in out["targets"].items():
        merged = {}
        ot = old_targets.get(code) or {}
        for row in ot.get("recent") or []:
            r = _row3(row, ot.get("open") if row[0] == ot.get("bar_date") else None)
            merged[r[0]] = r
        for row in t.get("recent") or []:
            r = _row3(row, t.get("open"))
            if r[0] not in merged:
                merged[r[0]] = r
            elif merged[r[0]][1] is None and r[1] is not None:
                merged[r[0]][1] = r[1]
        ds = sorted(merged.keys())[-12:]
        t["recent"] = [merged[d] for d in ds]
        if (ot.get("bar_date") or "") > t["bar_date"]:
            # fetched data older than stored anchor: keep stored top fields, only merge history
            t["bar_date"] = ot.get("bar_date")
            t["close"] = ot.get("close")
            t["open"] = ot.get("open")
            t["pct"] = ot.get("pct")
            t["features"] = ot.get("features")
    for code, ot in old_targets.items():
        if code not in out["targets"]:
            out["targets"][code] = ot
    return out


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
    d = snapshot["run_date"]
    b = snapshot.get("breadth")
    zt = snapshot.get("limit_pool") or {}
    lines = []
    lines.append("# 预测上下文 · run_date %s" % d)
    lines.append("")
    lines.append("数据源：腾讯行情（A股/港股，前复权日K）、Yahoo Finance（美股/加密，日K）、新浪或东财全A宽度、东财涨跌停池。")
    lines.append("逻辑：每个标的以本快照中「最新已完成交易日」bar_date 为锚，预测其下一个交易日收盘相对锚日收盘的涨跌方向。")
    lines.append("注意：A股/港股锚定 D 日收盘；美股锚定最近一个已收盘交易日（北京 16:30 时通常为前一交易日）；加密锚定最近一个已完成的 UTC 日线（北京 08:00 收盘）。")
    lines.append("")
    lines.append("## 全 A 市场宽度（情绪面，仅 A 股）")
    if b:
        lines.append("* 上涨 %d 家 / 下跌 %d 家 / 平盘 %d 家（样本 %d 只，来源 %s）" % (b["up"], b["down"], b["flat"], b["total"], b.get("source", "")))
        lines.append("* 涨停 %s 家 / 跌停 %s 家；近似统计：涨幅≥9.8%% 共 %d 家，跌幅≤-9.8%% 共 %d 家；最高连板 %s 板" % (
            zt.get("zt"), zt.get("dt"), b["limit_up_approx"], b["limit_down_approx"], zt.get("max_streak")))
        lines.append("* 两市总成交额（样本合计）：%s" % fmt_amount(b["total_amount"]))
    else:
        lines.append("* 宽度数据抓取失败（数据源限流），仅有涨停池：涨停 %s / 跌停 %s" % (zt.get("zt"), zt.get("dt")))
    lines.append("")
    lines.append("## 标的行情与特征（各标的锚定日收盘）")
    lines.append("| 分类 | 标的 | 代码 | 锚定日 | 收盘 | 当日 | 近5日 | 近20日 | 20日年化波动 | 距20日均线 | 站上20日均线 |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|")
    for t in cfg["targets"]:
        x = snapshot["targets"][t["code"]]
        f = x["features"]
        lines.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
            x["category"], t["name"], t["code"], x["bar_date"],
            ("%.3f" % x["close"]) if x["close"] < 100 else ("%.2f" % x["close"]),
            fmt_pct(x.get("pct")), fmt_pct(f.get("ret_5")), fmt_pct(f.get("ret_20")),
            ("%.0f%%" % (f["vol_20"] * 100)) if f.get("vol_20") is not None else "—",
            fmt_pct(f.get("dist_ma20")),
            "是" if f.get("above_ma20") else "否"))
    lines.append("")
    lines.append("## 历史战绩（截至上次结算）")
    res = load_results()
    if res:
        s = summarize(res, cfg)["overall"]
        lines.append("* 已结算 %d 条（平盘不计 %d 条）：AI 命中率 %s ｜ 常数看涨 %s ｜ 动量 %s ｜ Brier %s" % (
            s["n"], s["void"], fmt_pct(s["acc"], 1, False), fmt_pct(s["acc_always_up"], 1, False),
            fmt_pct(s["acc_momentum"], 1, False),
            ("%.4f" % s["brier"]) if s["brier"] is not None else "—"))
    else:
        lines.append("* 尚无已结算记录。")
    lines.append("")
    lines.append("## 预测任务（规则 %s）" % cfg.get("rules_version"))
    lines.append("* 对以下 %d 个标的各输出 1 条预测；ref_bar_date 必须等于上表该标的的锚定日" % len(cfg["targets"]))
    lines.append("* 输出文件：predictions/%s/%s/%s.json（schema 见 AGENT_GUIDE.md；已存在则不要改写）" % (d[:4], d[5:7], d))
    lines.append("* 平盘阈值（事先固定）：A股指数/ETF ±0.3%%，A股个股 ±0.5%%，港股 ±0.8%%，美股 ±0.8%%，加密 ±1.0%%；区间内记平盘（void 不计分）")
    lines.append("")
    write_text(p("data", "LATEST_CONTEXT.md"), "\n".join(lines) + "\n")


def main():
    import hashlib
    cfg = load_cfg()
    snap = build_snapshot()
    d = snap["run_date"]  # CN anchor bar_date (trading session date, never wall-clock date)
    path = snapshot_path(d)
    existing = read_json(path)
    created = existing is None
    revised = False
    if created:
        write_json(path, snap)
    else:
        merged = merge_snapshot(existing, snap)
        changed = json.dumps(merged["targets"], sort_keys=True) != json.dumps(existing.get("targets"), sort_keys=True)
        if changed:
            old_h = hashlib.sha256(C_canonical(existing).encode("utf-8")).hexdigest()
            write_json(path, merged)
            new_h = hashlib.sha256(C_canonical(merged).encode("utf-8")).hexdigest()
            log_p = p("data", "snapshot_updates.jsonl")
            import os
            os.makedirs(os.path.dirname(log_p), exist_ok=True)
            with open(log_p, "a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps({"ts": now_iso(), "run_date": d,
                                    "old_fetched_at": existing.get("fetched_at"),
                                    "reason": "snapshot merged with newly arrived completed bars; prior bars kept unchanged",
                                    "old_sha256": old_h, "new_sha256": new_h}, ensure_ascii=False) + "\n")
            revised = True
        snap = merged if changed else existing
        print("SNAPSHOT_MERGED_CHANGED=%d (prior bars immutable)" % int(changed))
    write_context(snap, cfg)
    print("RUN_DATE=%s NEW=%s REVISED=%s TARGETS=%d" % (d, int(created), int(revised), len(snap["targets"])))
    print("SNAPSHOT_PATH=data/snapshots/%s.json" % d)
    print("CONTEXT_PATH=data/LATEST_CONTEXT.md")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa
        print("FETCH_FAILED: %r" % (e,))
        sys.exit(1)










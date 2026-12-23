# -*- coding: utf-8 -*-
"""Paper trading engine (pure code, no model calls).

Order lifecycle:
  AI draft (portfolio/ai_drafts/YYYY/MM/D.json) + code-generated baselines
    -> synthesize & lock portfolio/decisions/YYYY/MM/D.json (hash chain)
    -> execute on next daily bar OPEN (price from snapshot recent [date, open, close])
    -> append-only portfolio/ledger.jsonl (every order_id written at most once)
    -> daily NAV snapshot appended to portfolio/nav.jsonl (dedupe by run_date on read)
"""
import argparse
import json
import math
import os
from datetime import datetime, timedelta, timezone

import common as C

CCY_BY_MARKET = {"cn": "CNY", "hk": "HKD", "us": "USD", "crypto": "USD"}


def load_pcfg():
    return C.read_json(C.p("config", "portfolio.json"))


def tradable_targets(cfg=None):
    cfg = cfg or C.load_cfg()
    return [t for t in cfg["targets"] if not (t["market"] == "cn" and "指数" in t["category"])]


def ccy_of(t):
    return CCY_BY_MARKET[t["market"]]


def fee_group(t):
    if t["market"] == "cn":
        return "cn_etf" if "ETF" in t["category"] else "cn_stock"
    return t["market"]


def lot_size(pcfg, t):
    if t["code"] in (pcfg.get("lot_override") or {}):
        return float(pcfg["lot_override"][t["code"]])
    return float(pcfg["lot_default"].get(t["market"], 1))


def floor_lot(qty, lot):
    if lot <= 0:
        return round(max(0.0, qty), 8)
    return round(math.floor(qty / lot + 1e-9) * lot, 8)


def now_bj():
    return datetime.now(timezone(timedelta(hours=8)))


def decision_gate(pcfg, force=False):
    if force:
        return True, "forced (manual override)"
    bj = now_bj()
    w0, w1 = pcfg.get("decision_window_bj", ["16:00", "18:30"])
    hm = bj.strftime("%H:%M")
    if not (w0 <= hm <= w1):
        return False, "outside decision window (%s-%s BJ), now %s" % (w0, w1, hm)
    if bj.weekday() >= 5:
        return False, "weekend"
    dates = C.list_snapshot_dates()
    if not dates:
        return False, "no snapshot"
    snap = C.load_snapshot(dates[-1]) or {}
    run_d = snap.get("run_date") or snap.get("date") or dates[-1]
    today = bj.strftime("%Y-%m-%d")
    if run_d != today:
        return False, "snapshot run_date %s != today %s" % (run_d, today)
    t0 = (pcfg and (C.load_cfg()["targets"][0]["code"])) or "000300"
    bar = (snap.get("targets", {}).get(t0, {}) or {}).get("bar_date")
    if bar != today:
        return False, "cn bar_date %s != today %s (holiday or data not ready)" % (bar, today)
    return True, "open"


def decision_path(d):
    y, m, _ = d.split("-")
    return C.p("portfolio", "decisions", y, m, d + ".json")


def draft_path(d):
    y, m, _ = d.split("-")
    return C.p("portfolio", "ai_drafts", y, m, d + ".json")


def list_decision_dates():
    base = C.p("portfolio", "decisions")
    out = []
    if not os.path.isdir(base):
        return out
    for y in os.listdir(base):
        for m in os.listdir(os.path.join(base, y)):
            mdir = os.path.join(base, y, m)
            if not os.path.isdir(mdir):
                continue
            for f in os.listdir(mdir):
                if f.endswith(".json") and len(f) == 15:
                    out.append(f[:-5])
    return sorted(set(out))


def load_decisions():
    return {d: C.read_json(decision_path(d)) for d in list_decision_dates()}


def lock_decision_chain():
    out = {}
    prev = "genesis"
    for d in list_decision_dates():
        pth = decision_path(d)
        doc = C.read_json(pth)
        h = C.compute_hash(prev, C.lock_payload(doc))
        if doc.get("hash"):
            if doc["hash"] != h:
                raise SystemExit("PORTFOLIO_HASH_CHAIN_MISMATCH %s" % d)
        else:
            doc["prev_hash"] = prev
            doc["hash"] = h
            doc["locked_at"] = C.now_iso()
            C.write_json(pth, doc)
        prev = doc["hash"]
        out[d] = doc
    return out


def append_jsonl(path, row):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def read_jsonl(path):
    if not os.path.exists(path):
        return []
    rows = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                rows.append(json.loads(line))
    return rows


def _ledger_path():
    return C.p("portfolio", "ledger.jsonl")


def _nav_path():
    return C.p("portfolio", "nav.jsonl")


def _events_path():
    return C.p("portfolio", "events.jsonl")


def validate_ai_weights(w, codes, ccy_map, pcfg):
    if not isinstance(w, dict):
        return None, "weights not dict"
    if sorted(w.keys()) != sorted(codes):
        return None, "weights keys mismatch (%d vs %d)" % (len(w), len(codes))
    cap = float(pcfg["ai_max_single_weight"])
    out = {}
    sub_sum = {}
    for c in codes:
        v = w[c]
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return None, "non numeric weight for " + c
        if v < 0 or v > cap + 1e-9:
            return None, "weight out of range for %s: %s" % (c, v)
        out[c] = round(float(v), 6)
        ccy = ccy_map[c]
        sub_sum[ccy] = sub_sum.get(ccy, 0.0) + out[c]
    for ccy, s in sub_sum.items():
        if s > 1.0 + 1e-9:
            return None, "sub account weight sum > 1 for %s: %.4f" % (ccy, s)
    return out, None


def _equal_weights(codes, ccy_map):
    out = {}
    for ccy in ("CNY", "HKD", "USD"):
        cs = [c for c in codes if ccy_map[c] == ccy]
        for c in cs:
            out[c] = round(1.0 / len(cs), 6) if cs else 0.0
    return out


def synthesize_and_lock(pcfg, cfg, force=False, decision_date=None):
    ok, why = decision_gate(pcfg, force=force)
    if not ok:
        return None, "gate closed: " + why
    dates = C.list_snapshot_dates()
    if not dates:
        return None, "no snapshots"
    d = decision_date or (C.load_snapshot(dates[-1]) or {}).get("run_date") or dates[-1]
    if os.path.exists(decision_path(d)):
        return lock_decision_chain()[d], "already locked"
    snap = C.load_snapshot(d) or C.load_snapshot(dates[-1])
    tlist = tradable_targets(cfg)
    codes = [t["code"] for t in tlist]
    tmap = {t["code"]: t for t in tlist}
    ccy_map = {c: ccy_of(tmap[c]) for c in codes}

    weights = {}
    meta = {}
    draft = C.read_json(draft_path(d))
    if draft is not None:
        w_ai, err = validate_ai_weights(draft.get("weights"), codes, ccy_map, pcfg)
        if err:
            append_jsonl(_events_path(), {"ts": C.now_iso(), "type": "ai_draft_invalid", "date": d, "error": err})
        else:
            weights["ai_free"] = w_ai
            meta["ai_free"] = {"source": "ai", "summary": draft.get("summary", ""), "model": draft.get("model", "workbuddy")}
    else:
        append_jsonl(_events_path(), {"ts": C.now_iso(), "type": "ai_draft_missing", "date": d})

    pred = C.load_prediction(d)
    if pred:
        pmap = {p["target"]: p for p in pred.get("predictions", [])}
        su = float(pcfg["signal_up_weight"])
        weights["signal_bot"] = {c: (su if pmap.get(c, {}).get("direction") == "up" else 0.0) for c in codes}
        meta["signal_bot"] = {"source": "rule", "signal_date": d}

    decs = load_decisions()
    has_bh = any("buy_hold" in (x.get("weights") or {}) for x in decs.values())
    if not has_bh and "ai_free" in weights:
        weights["buy_hold"] = _equal_weights(codes, ccy_map)
        meta["buy_hold"] = {"source": "rule_init"}

    if not weights:
        append_jsonl(_events_path(), {"ts": C.now_iso(), "type": "no_valid_account_weights", "date": d})
        return None, "no valid weights to lock"
    ref = {}
    for c in codes:
        ref[c] = ((snap.get("targets") or {}).get(c) or {}).get("bar_date") or d
    doc = {"date": d, "generated_at": C.now_iso(), "rules_version": pcfg["rules_version"],
           "ref_bar_dates": ref, "weights": weights, "meta": meta}
    C.write_json(decision_path(d), doc)
    locked = lock_decision_chain()
    return locked[d], "locked"


def _new_acct_state(pcfg):
    cash = {k: float(v) for k, v in pcfg["initial_cash"].items()}
    return {"cash": cash, "pos": {}, "cost": {}}


def replay_state(pcfg, ledger):
    st = {}
    for a in pcfg["accounts"]:
        st[a["id"]] = _new_acct_state(pcfg)
    done = set()
    for r in ledger:
        done.add(r["order_id"])
        if r.get("status") != "filled":
            continue
        s = st[r["account"]]
        code, ccy, qty = r["code"], r["ccy"], float(r["qty"])
        if r["side"] == "buy":
            s["cash"][ccy] = round(s["cash"][ccy] - r["cash_out"], 6)
            s["pos"][code] = round(s["pos"].get(code, 0.0) + qty, 8)
            s["cost"][code] = round(s["cost"].get(code, 0.0) + r["cash_out"], 6)
        else:
            s["cash"][ccy] = round(s["cash"][ccy] + r["cash_in"], 6)
            s["pos"][code] = round(s["pos"].get(code, 0.0) - qty, 8)
            s["cost"][code] = round(s["cost"].get(code, 0.0) - r.get("cost_removed", 0.0), 6)
    return st, done


def _latest_prices(ohlc):
    close, bdate, prev_close = {}, {}, {}
    for code, m in ohlc.items():
        if not m:
            continue
        ds = sorted(m.keys())
        last = ds[-1]
        bdate[code] = last
        close[code] = m[last]["close"]
        prev_close[code] = m[ds[-2]]["close"] if len(ds) >= 2 else None
    return close, bdate, prev_close


def _limit_band(t):
    if t["market"] != "cn" or "ETF" in t["category"]:
        return None
    return 0.198 if t["code"].startswith(("300", "301", "688")) else 0.098


def _quote(pcfg, t, side, open_px, qty):
    fc = pcfg["fees"][fee_group(t)]
    slip = float(fc["slippage_bps"]) / 10000.0
    px = open_px * (1 + slip) if side == "buy" else open_px * (1 - slip)
    gross = px * qty
    fee = max(float(fc["min_commission"]), gross * float(fc["commission_rate"])) if qty > 0 else 0.0
    tax = gross * (float(fc["tax_buy"]) if side == "buy" else float(fc["tax_sell"]))
    if side == "buy":
        return {"price": round(px, 6), "gross": round(gross, 6), "fee": round(fee, 6),
                "tax": round(tax, 6), "cash_out": round(gross + fee + tax, 6)}
    return {"price": round(px, 6), "gross": round(gross, 6), "fee": round(fee, 6),
            "tax": round(tax, 6), "cash_in": round(gross - fee - tax, 6)}


def _base_row(acc_id, code, ccy, t, d, w, ref, exec_d, run_date):
    return {"order_id": "%s:%s:%s" % (acc_id, d, code), "account": acc_id, "decision_date": d,
            "code": code, "ccy": ccy, "market": t["market"], "weight_target": w,
            "ref_bar_date": ref, "exec_bar_date": exec_d, "recorded_run_date": run_date}


def _exec_one(pcfg, st_acc, t, acc_id, d, w, ref, exec_d, open_px, ohlc, run_date, ccy_map, last_close, only_side=None):
    code = t["code"]
    ccy = ccy_of(t)
    row = _base_row(acc_id, code, ccy, t, d, w, ref, exec_d, run_date)
    cash = st_acc["cash"][ccy]
    pos = st_acc["pos"].get(code, 0.0)
    lot = lot_size(pcfg, t)

    ds_before = [x for x in ohlc.get(code, {}) if x < exec_d]
    prev_c = ohlc[code][max(ds_before)]["close"] if ds_before else None

    equity = cash
    for k, q in st_acc["pos"].items():
        if ccy_map.get(k) == ccy:
            equity += q * (last_close.get(k) or open_px)
    if w == 0 and pos > 0:
        side, qty = "sell", pos
        if only_side and side != only_side:
            return None, None
    else:
        target_shares = floor_lot(w * equity / open_px, lot)
        diff = round(target_shares - pos, 8)
        side = "buy" if diff > 0 else "sell"
        if abs(diff) < lot * 0.999:
            if only_side != "buy":
                return None, None
            row.update({"status": "noop", "reason": "差额不足一手"})
            return row, None
        qty = floor_lot(diff, lot) if side == "buy" else min(pos, floor_lot(-diff, lot))
    if only_side and side != only_side:
        return None, None

    band = _limit_band(t)
    if band and prev_c:
        if side == "buy" and open_px >= prev_c * (1 + band) - 1e-6:
            row.update({"status": "skipped", "reason": "开盘涨停不可买"})
            return row, None
        if side == "sell" and open_px <= prev_c * (1 - band) + 1e-6:
            row.update({"status": "skipped", "reason": "开盘跌停不可卖"})
            return row, None

    if side == "buy":
        q = floor_lot(min(qty, cash / max(open_px, 1e-9)), lot)
        for _ in range(5):
            if q <= 0:
                break
            qt = _quote(pcfg, t, "buy", open_px, q)
            if qt["cash_out"] <= cash + 1e-6:
                break
            q = floor_lot(q - lot, lot)
        if q <= 0:
            row.update({"status": "noop", "reason": "现金不足一手"})
            return row, None
        qt = _quote(pcfg, t, "buy", open_px, q)
        st_acc["cash"][ccy] = round(cash - qt["cash_out"], 6)
        st_acc["pos"][code] = round(pos + q, 8)
        st_acc["cost"][code] = round(st_acc["cost"].get(code, 0.0) + qt["cash_out"], 6)
        row.update({"status": "filled", "side": "buy", "qty": q, "open": open_px, **qt})
        return row, qt
    else:
        q = round(min(qty, pos), 8)
        if q <= 0:
            row.update({"status": "noop", "reason": "无持仓可卖"})
            return row, None
        qt = _quote(pcfg, t, "sell", open_px, q)
        removed = (st_acc["cost"].get(code, 0.0) * (q / pos)) if pos > 0 else 0.0
        realized = qt["cash_in"] - removed
        st_acc["cash"][ccy] = round(cash + qt["cash_in"], 6)
        st_acc["pos"][code] = round(pos - q, 8)
        st_acc["cost"][code] = round(st_acc["cost"].get(code, 0.0) - removed, 6)
        row.update({"status": "filled", "side": "sell", "qty": q, "open": open_px, **qt,
                    "cost_removed": round(removed, 6), "realized": round(realized, 6)})
        return row, qt


def _parse_d(s):
    return datetime.strptime(s, "%Y-%m-%d").date()


def execute_and_value(pcfg, cfg):
    lock_decision_chain()
    decs = load_decisions()
    ledger = read_jsonl(_ledger_path())
    st, done = replay_state(pcfg, ledger)
    ohlc = C.collect_ohlc(C.list_snapshot_dates())
    last_close, last_bar, _ = _latest_prices(ohlc)
    snap_dates = C.list_snapshot_dates()
    run_date = snap_dates[-1]
    if snap_dates:
        sd = C.load_snapshot(snap_dates[-1]) or {}
        run_date = sd.get("run_date") or sd.get("date") or snap_dates[-1]
    tlist = tradable_targets(cfg)
    tmap = {t["code"]: t for t in tlist}
    codes = [t["code"] for t in tlist]
    ccy_map = {c: ccy_of(tmap[c]) for c in codes}
    dec_dates = sorted(decs.keys())

    new_rows = []
    filled_now = 0
    code_idx = {c: i for i, c in enumerate(codes)}
    for acc in [a["id"] for a in pcfg["accounts"]]:
        work = []
        for code in codes:
            entries = []
            for d in dec_dates:
                w = (decs[d].get("weights") or {}).get(acc, {}).get(code)
                if w is None:
                    continue
                oid = "%s:%s:%s" % (acc, d, code)
                if oid in done:
                    continue
                ref = decs[d].get("ref_bar_dates", {}).get(code) or d
                future = sorted(x for x in ohlc.get(code, {}) if x > ref)
                entries.append((d, w, ref, future[0] if future else None, oid))
            for i, (d, w, ref, exec_d, oid) in enumerate(entries):
                if exec_d is None and i < len(entries) - 1:
                    r = _base_row(acc, code, ccy_map[code], tmap[code], d, w, ref, "", run_date)
                    r.update({"status": "superseded", "reason": "尚未到成交日，被更晚决策替代"})
                    new_rows.append(r)
                    done.add(oid)
                    continue
                if exec_d is None:
                    continue
                o = ohlc[code][exec_d].get("open")
                if o is None or o <= 0:
                    r = _base_row(acc, code, ccy_map[code], tmap[code], d, w, ref, exec_d, run_date)
                    r.update({"status": "skipped", "reason": "缺开盘价"})
                    new_rows.append(r)
                    done.add(oid)
                    continue
                if (_parse_d(run_date) - _parse_d(exec_d)).days > 7:
                    r = _base_row(acc, code, ccy_map[code], tmap[code], d, w, ref, exec_d, run_date)
                    r.update({"status": "skipped", "reason": "价格陈旧>7天(疑似停牌/数据缺失)"})
                    new_rows.append(r)
                    done.add(oid)
                    continue
                work.append((exec_d, d, code_idx[code], code, w, ref, o))
        work.sort(key=lambda x: (x[0], x[1], x[2]))
        groups = []
        for it in work:
            key = (it[0], it[1])
            if groups and groups[-1][0] == key:
                groups[-1][1].append(it)
            else:
                groups.append((key, [it]))
        for _, items in groups:
            for pass_side in ("sell", "buy"):
                for (exec_d, d, _, code, w, ref, o) in items:
                    r, _ = _exec_one(pcfg, st[acc], tmap[code], acc, d, w, ref, exec_d, o, ohlc, run_date, ccy_map, last_close, only_side=pass_side)
                    if r is not None and r["order_id"] not in done:
                        new_rows.append(r)
                        done.add(r["order_id"])
                        if r.get("status") == "filled":
                            filled_now += 1
    for r in new_rows:
        append_jsonl(_ledger_path(), r)

    fx = pcfg["display_fx"]
    nav_row = {"run_date": run_date, "recorded_at": C.now_iso(), "accounts": {}}
    for a in pcfg["accounts"]:
        aid = a["id"]
        nav_row["accounts"][aid] = _value_account(pcfg, st[aid], last_close, last_bar, fx, ccy_map)
    append_jsonl(_nav_path(), nav_row)
    return nav_row, filled_now


def _value_account(pcfg, s, last_close, last_bar, fx, ccy_map):
    init_ccy = pcfg["initial_cash"]
    num = 0.0
    den = 0.0
    sub = {}
    for ccy in ("CNY", "HKD", "USD"):
        mv = sum(q * (last_close.get(k) or 0.0) for k, q in s["pos"].items() if ccy_map.get(k) == ccy)
        eq = s["cash"].get(ccy, 0.0) + mv
        sub[ccy] = {"cash": round(s["cash"].get(ccy, 0.0), 2), "market_value": round(mv, 2),
                    "equity": round(eq, 2), "ret": round(eq / init_ccy.get(ccy, 1) - 1, 6)}
        num += eq * fx.get(ccy, 1.0)
        den += init_ccy.get(ccy, 0.0) * fx.get(ccy, 1.0)
    return {"total_nav": round(num / den, 6) if den else 1.0, "sub": sub}


def load_nav_series():
    out = {}
    for r in read_jsonl(_nav_path()):
        out[r["run_date"]] = r
    return [out[k] for k in sorted(out)]


def write_state_summary(pcfg, cfg):
    st = current_state(pcfg)
    navs = load_nav_series()
    ohlc = C.collect_ohlc(C.list_snapshot_dates())
    last_close, last_bar, _ = _latest_prices(ohlc)
    tlist = tradable_targets(cfg)
    tmap = {t["code"]: t for t in tlist}
    lines = ["# 模拟盘当前状态（代码生成，供 AI 调仓参考）", ""]
    last_nav = navs[-1]["accounts"] if navs else {}
    for a in pcfg["accounts"]:
        aid = a["id"]
        nv = last_nav.get(aid, {}).get("total_nav", 1.0)
        lines.append("## %s（%s） 最新总净值 %.4f" % (a["label"], aid, nv))
        sub = (last_nav.get(aid, {}) or {}).get("sub", {})
        for ccy in ("CNY", "HKD", "USD"):
            d = sub.get(ccy) or {}
            lines.append("* %s：现金 %.0f，市值 %.0f，净值权益 %.0f，本币累计收益 %s" % (
                ccy, d.get("cash", st[aid]["cash"].get(ccy, 0)), d.get("market_value", 0),
                d.get("equity", st[aid]["cash"].get(ccy, 0)),
                ("%.2f%%" % (d.get("ret", 0) * 100)) if d else "0.00%"))
        if aid == "ai_free":
            lines.append("")
            lines.append("| 标的 | 代码 | 币种 | 持仓数量 | 参考价(bar日) | 市值(本币) | 占该币种权益 | 浮动盈亏 |")
            lines.append("|---|---|---|---|---|---|---|---|")
            sub_eq = (last_nav.get(aid, {}) or {}).get("sub", {})
            for code in [t["code"] for t in tlist]:
                t = tmap[code]
                ccy = ccy_of(t)
                q = st[aid]["pos"].get(code, 0.0)
                if q <= 1e-9:
                    continue
                px = last_close.get(code) or 0.0
                mv = q * px
                eq = (sub_eq.get(ccy) or {}).get("equity") or mv
                cb = st[aid]["cost"].get(code, 0.0)
                pnl = (mv - cb) / cb if cb > 0 else None
                lines.append("| %s | %s | %s | %s | %s (%s) | %.0f | %.1f%% | %s |" % (
                    t["name"], code, ccy, round(q, 4), round(px, 3), last_bar.get(code, "—"),
                    mv, (mv / eq * 100) if eq else 0, ("%.1f%%" % (pnl * 100)) if pnl is not None else "—"))
        lines.append("")
    fills = [r for r in read_jsonl(_ledger_path()) if r.get("status") == "filled"][-12:]
    lines.append("## 最近成交（最多 12 条）")
    for r in reversed(fills):
        lines.append("* [%s] %s %s %s %s %s股 @%.3f（open %.3f），费用+税 %.2f，日期 bar %s" % (
            r["account"], r["exec_bar_date"], r["code"], r["side"], r["qty"], r["qty"], r["price"], r["open"], r.get("fee", 0) + r.get("tax", 0), r["exec_bar_date"]))
    if not fills:
        lines.append("* 暂无成交")
    C.write_text(C.p("portfolio", "STATE_SUMMARY.md"), "\n".join(lines) + "\n")


def current_state(pcfg):
    return replay_state(pcfg, read_jsonl(_ledger_path()))[0]


def pre_run():
    pcfg = load_pcfg()
    cfg = C.load_cfg()
    _, filled = execute_and_value(pcfg, cfg)
    write_state_summary(pcfg, cfg)
    navs = load_nav_series()
    nav = navs[-1]["accounts"] if navs else {}
    print("PRE_OK FILLED_NOW=%d NAVS=%s" % (filled, {k: v["total_nav"] for k, v in nav.items()}))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["pre", "gate"])
    ap.add_argument("--force-window", action="store_true")
    args = ap.parse_args()
    pcfg = load_pcfg()
    if args.cmd == "gate":
        ok, why = decision_gate(pcfg, force=args.force_window)
        print("GATE=%s REASON=%s" % ("OPEN" if ok else "CLOSED", why))
    else:
        pre_run()


if __name__ == "__main__":
    main()






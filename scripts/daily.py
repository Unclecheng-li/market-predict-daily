# -*- coding: utf-8 -*-
"""Lock predictions, settle against each target's next bar, rebuild reports, push (v2)."""
import argparse
import json
import os
import subprocess

import common as C
import pages
import portfolio as PF
import portfolio_report as PR


def validate(doc, d, cfg):
    errs = []
    if doc.get("date") != d:
        errs.append("date mismatch")
    preds = doc.get("predictions")
    if not isinstance(preds, list):
        return ["predictions must be list"]
    want = sorted(t["code"] for t in cfg["targets"])
    got = sorted(p.get("target") for p in preds if isinstance(p, dict))
    if got != want:
        errs.append("target set mismatch: %d vs %d" % (len(got), len(want)))
    snap = C.load_snapshot(d) or {}
    st = snap.get("targets") or {}
    for pr in preds:
        if not isinstance(pr, dict):
            errs.append("item not object")
            continue
        code = pr.get("target")
        if pr.get("direction") not in ("up", "down"):
            errs.append("%s bad direction" % code)
        prob = pr.get("prob")
        if isinstance(prob, bool) or not isinstance(prob, (int, float)) or not (0.5 <= prob <= 0.95):
            errs.append("%s bad prob" % code)
        rs = pr.get("reason")
        if not isinstance(rs, str) or not rs.strip() or len(rs) > 120:
            errs.append("%s bad reason" % code)
        ref = pr.get("ref_bar_date")
        if not isinstance(ref, str) or not ref:
            errs.append("%s missing ref_bar_date" % code)
        elif code in st and ref != st[code].get("bar_date"):
            errs.append("%s ref_bar_date %s != snapshot bar_date %s" % (code, ref, st[code].get("bar_date")))
    return errs


def lock_all(cfg):
    preds = {}
    prev = "genesis"
    for d in C.list_pred_dates():
        path = C.pred_path(d)
        doc = C.read_json(path)
        h = C.compute_hash(prev, C.lock_payload(doc))
        if doc.get("hash"):
            if doc["hash"] != h:
                raise SystemExit("HASH_CHAIN_MISMATCH %s" % d)
        else:
            errs = validate(doc, d, cfg)
            if errs:
                raise SystemExit("INVALID_PREDICTION %s: %s" % (d, "; ".join(errs)))
            doc["prev_hash"] = prev
            doc["hash"] = h
            doc["locked_at"] = C.now_iso()
            C.write_json(path, doc)
            print("LOCKED=%s %s" % (d, h[:10]))
        prev = doc["hash"]
        preds[d] = doc
    return preds


def collect_bars(snap_dates):
    ohlc = C.collect_ohlc(snap_dates)
    return {code: {d: v["close"] for d, v in m.items()} for code, m in ohlc.items()}


def settle(cfg, snap_dates, preds):
    rows = C.load_results()
    done = {(r["pred_date"], r["target"], r["horizon"]) for r in rows}
    tmap = C.target_map(cfg)
    bars = collect_bars(snap_dates)
    new = []
    for d in sorted(preds):
        for pr in preds[d]["predictions"]:
            code = pr["target"]
            hz = int(pr.get("horizon", 1))
            if (d, code, hz) in done:
                continue
            ref = pr.get("ref_bar_date") or d
            bm = bars.get(code) or {}
            base = bm.get(ref)
            if base is None:
                print("WARN no base bar for %s @%s" % (code, ref))
                continue
            future = sorted(x for x in bm if x > ref)
            if not future:
                continue
            r_date = future[0]
            rc = bm[r_date]
            prev_dates = sorted(x for x in bm if x < ref)
            prev_c = bm[prev_dates[-1]] if prev_dates else None
            th = tmap[code]["threshold"]
            ret = rc / base - 1
            outcome = C.outcome_of(ret, th)
            void = outcome == "flat"
            p_up = pr["prob"] if pr["direction"] == "up" else 1 - pr["prob"]
            mom = "up" if (prev_c is None or base >= prev_c) else "down"
            new.append({
                "pred_date": d, "ref_bar_date": ref, "resolve_date": r_date,
                "target": code, "horizon": hz,
                "direction": pr["direction"], "prob": pr["prob"], "p_up": round(p_up, 6),
                "reason": pr.get("reason", ""), "threshold": th,
                "base_close": base, "resolve_close": rc, "ret": ret,
                "outcome": outcome, "void": void,
                "hit": None if void else (pr["direction"] == outcome),
                "hit_always_up": None if void else (outcome == "up"),
                "momentum_dir": mom,
                "hit_momentum": None if void else (mom == outcome),
                "brier": None if void else (p_up - (1.0 if outcome == "up" else 0.0)) ** 2,
                "locked_hash": preds[d]["hash"],
            })
            done.add((d, code, hz))
    if new:
        C.append_results(new)
    return len(new), len(rows) + len(new)


def git(*args):
    cmd = ["git", "-c", "user.name=UncleCheng", "-c", "user.email=iamloli@foxmail.com"] + list(args)
    return subprocess.run(cmd, cwd=C.ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")


def publish(snap_dates):
    if not os.path.isdir(os.path.join(C.ROOT, ".git")):
        print("GIT_NOT_INITIALIZED")
        return
    git("add", "-A")
    if not git("status", "--porcelain").stdout.strip():
        print("GIT_NOTHING_TO_COMMIT")
        return
    c = git("commit", "-m", "daily: %s predict and settle" % snap_dates[-1])
    if c.returncode != 0:
        print((c.stdout + c.stderr)[-400:])
        raise SystemExit("GIT_COMMIT_FAILED")
    p = git("push", "origin", "HEAD")
    if p.returncode != 0:
        print(p.stderr[-400:])
        raise SystemExit("GIT_PUSH_FAILED")
    print("PUSHED=1")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--push", action="store_true")
    ap.add_argument("--reports-only", action="store_true")
    ap.add_argument("--force-window", action="store_true")
    args = ap.parse_args()
    cfg = C.load_cfg()
    pcfg = PF.load_pcfg()
    snaps = C.list_snapshot_dates()
    if not snaps:
        raise SystemExit("NO_SNAPSHOTS_RUN_FETCH_FIRST")
    if args.reports_only:
        pages.write_all(cfg)
        PR.write_all()
        print("REPORTS_REBUILT=%d" % len(snaps))
        return
    preds = lock_all(cfg)
    _, filled_pre = PF.execute_and_value(pcfg, cfg)
    doc_p, msg_p = PF.synthesize_and_lock(pcfg, cfg, force=args.force_window)
    print("PORTFOLIO_DECISION=%s (%s)" % (doc_p["date"] if doc_p else "NONE", msg_p))
    nav_row, filled_post = PF.execute_and_value(pcfg, cfg)
    filled_now = filled_pre + filled_post
    PF.write_state_summary(pcfg, cfg)
    n_new, n_total = settle(cfg, snaps, preds)
    info = pages.write_all(cfg)
    PR.write_all()
    navs_short = {k: v["total_nav"] for k, v in nav_row["accounts"].items()}
    print("PORTFOLIO_FILLED_NOW=%d NAVS=%s" % (filled_now, json.dumps(navs_short)))
    print("SETTLED_NEW=%d TOTAL_RESULTS=%d REPORTS=%s" % (n_new, n_total, json.dumps(info)))
    print("LATEST_SNAPSHOT=%s" % snaps[-1])
    if args.push:
        publish(snaps)


if __name__ == "__main__":
    main()



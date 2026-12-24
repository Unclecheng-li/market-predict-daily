# -*- coding: utf-8 -*-
"""Shared helpers: paths, hashing, stats."""
import hashlib
import json
import os
from datetime import datetime, timezone, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CN_TZ = timezone(timedelta(hours=8))


def now_iso():
    return datetime.now(CN_TZ).strftime("%Y-%m-%dT%H:%M:%S%z")


def p(*parts):
    return os.path.join(ROOT, *parts)


def write_text(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def read_json(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def write_json(path, obj):
    write_text(path, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


def load_cfg():
    return read_json(p("config", "targets.json"))


def target_map(cfg):
    return {t["code"]: t for t in cfg["targets"]}


# ---------- snapshots ----------

def snapshot_dir():
    return p("data", "snapshots")


def list_snapshot_dates():
    d = snapshot_dir()
    if not os.path.isdir(d):
        return []
    out = [f[:-5] for f in os.listdir(d) if f.endswith(".json") and len(f) == 15]
    return sorted(out)


def snapshot_path(d):
    return p("data", "snapshots", d + ".json")


def load_snapshot(d):
    return read_json(snapshot_path(d))


# ---------- predictions ----------

def pred_path(d):
    y, m, _ = d.split("-")
    return p("predictions", y, m, d + ".json")


def list_pred_dates():
    base = p("predictions")
    out = []
    if not os.path.isdir(base):
        return out
    for y in os.listdir(base):
        ydir = os.path.join(base, y)
        if not os.path.isdir(ydir):
            continue
        for m in os.listdir(ydir):
            mdir = os.path.join(ydir, m)
            if not os.path.isdir(mdir):
                continue
            for f in os.listdir(mdir):
                if f.endswith(".json") and len(f) == 15:
                    out.append(f[:-5])
    return sorted(out)


def load_prediction(d):
    return read_json(pred_path(d))


# ---------- hash chain ----------

def canonical(payload):
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def compute_hash(prev_hash, payload):
    raw = (prev_hash or "") + "|" + canonical(payload)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def lock_payload(doc):
    return {k: v for k, v in doc.items() if k not in ("hash", "prev_hash", "locked_at")}


# ---------- results ----------

def results_path():
    return p("data", "results.jsonl")


def load_results():
    path = results_path()
    rows = []
    if not os.path.exists(path):
        return rows
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def append_results(new_rows):
    if not new_rows:
        return
    os.makedirs(os.path.dirname(results_path()), exist_ok=True)
    with open(results_path(), "a", encoding="utf-8", newline="\n") as f:
        for r in new_rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


# ---------- scoring helpers ----------

def outcome_of(ret, threshold):
    if ret >= threshold:
        return "up"
    if ret <= -threshold:
        return "down"
    return "flat"


def _agg(rows):
    total = len(rows)
    decided = [r for r in rows if not r.get("void")]
    n = len(decided)
    out = {
        "rows": total,
        "n": n,
        "void": total - n,
        "flat_rate": (total - n) / total if total else None,
        "hits": 0,
        "acc": None,
        "acc_always_up": None,
        "acc_momentum": None,
        "brier": None,
    }
    if n:
        out["hits"] = sum(1 for r in decided if r["hit"])
        out["acc"] = out["hits"] / n
        out["acc_always_up"] = sum(1 for r in decided if r["hit_always_up"]) / n
        out["acc_momentum"] = sum(1 for r in decided if r["hit_momentum"]) / n
        out["brier"] = sum(r["brier"] for r in decided) / n
    return out


def summarize(results, cfg):
    targets = [t["code"] for t in cfg["targets"]]
    s = {"overall": _agg(results)}
    s["by_target"] = {t: _agg([r for r in results if r["target"] == t]) for t in targets}

    # calibration buckets by stated P(up)
    buckets = []
    for lo, hi in ((0.5, 0.6), (0.6, 0.7), (0.7, 0.8), (0.8, 1.01)):
        rows = [r for r in results if lo <= (r.get("p_up") if r.get("p_up") is not None else r["prob"]) < hi]
        dec = [r for r in rows if not r.get("void")]
        buckets.append({
            "label": f"{int(lo * 100)}–{int(min(hi, 1.0) * 100)}%",
            "rows": len(rows),
            "n": len(dec),
            "mean_prob": (sum((r.get("p_up") if r.get("p_up") is not None else r["prob"]) for r in dec) / len(dec)) if dec else None,
            "up_rate": (sum(1 for r in dec if r["outcome"] == "up") / len(dec)) if dec else None,
        })
    s["buckets"] = buckets

    # cumulative accuracy in settle order
    ordered = sorted(results, key=lambda r: (r["resolve_date"], r["pred_date"], r["target"]))
    cum = []
    hits = au = mo = n = 0
    for r in ordered:
        if r.get("void"):
            continue
        n += 1
        hits += 1 if r["hit"] else 0
        au += 1 if r["hit_always_up"] else 0
        mo += 1 if r["hit_momentum"] else 0
        cum.append({
            "date": r["resolve_date"],
            "n": n,
            "acc": hits / n,
            "acc_always_up": au / n,
            "acc_momentum": mo / n,
        })
    s["cum"] = cum
    return s


def collect_ohlc(snap_dates):
    """code -> {bar_date: {"open": float|None, "close": float}} merged across snapshots.

    Handles v2 tuples [date, open, close], legacy [date, close], and legacy snapshots
    without 'recent' (only their own bar date has a known open).
    """
    out = {}
    for s in snap_dates:
        doc = load_snapshot(s) or {}
        for code, t in (doc.get("targets") or {}).items():
            m = out.setdefault(code, {})
            if "recent" in t:
                for row in t["recent"]:
                    if len(row) >= 3:
                        d, o, c = row[0], row[1], row[2]
                    else:
                        d, c = row[0], row[1]
                        o = t.get("open") if d == (t.get("bar_date") or doc.get("date")) else None
                    if d not in m:
                        m[d] = {"open": o, "close": c}
                    elif m[d].get("open") is None and o is not None:
                        m[d]["open"] = o  # fill missing open only; never rewrite a stored close
            elif t.get("close") is not None:
                d0 = t.get("bar_date") or doc.get("date")
                if d0 and d0 not in m:
                    m[d0] = {"open": t.get("open"), "close": t["close"]}
    return out


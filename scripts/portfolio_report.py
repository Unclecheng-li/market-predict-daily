# -*- coding: utf-8 -*-
"""Paper portfolio HTML reports (portfolio/index.html, daily/weekly/monthly)."""
import math
from datetime import date

import common as C
import portfolio as PF
from reports import shell, kpi, table, e, pct

COLORS = {"ai_free": "#ff5a2e", "signal_bot": "#ffb020", "buy_hold": "#8b94a3"}


def _fee_disp(pcfg, r):
    return (float(r.get("fee", 0)) + float(r.get("tax", 0))) * pcfg["display_fx"].get(r.get("ccy"), 1.0)


def _gross_disp(pcfg, r):
    return float(r.get("gross", 0)) * pcfg["display_fx"].get(r.get("ccy"), 1.0)


def _den_disp(pcfg):
    return sum(v * pcfg["display_fx"].get(k, 1.0) for k, v in pcfg["initial_cash"].items())


def _max_dd(nav_list):
    peak = nav_list[0] if nav_list else 1.0
    dd = 0.0
    for v in nav_list:
        peak = max(peak, v)
        if peak > 0:
            dd = min(dd, v / peak - 1)
    return dd


def _fifo_stats(ledger, acc, fx):
    queues = {}
    wins = losses = 0
    win_ret = loss_ret = 0.0
    for r in ledger:
        if r.get("account") != acc or r.get("status") != "filled":
            continue
        code = r["code"]
        q = queues.setdefault(code, [])
        if r["side"] == "buy":
            q.append([float(r["qty"]), float(r["cash_out"])])
        else:
            rem = float(r["qty"])
            cost = 0.0
            while rem > 1e-9 and q:
                lot_q, lot_cost = q[0]
                take = min(rem, lot_q)
                cost += lot_cost * (take / lot_q)
                q[0][0] -= take
                q[0][1] *= (lot_q - take) / lot_q if lot_q > 0 else 0
                rem -= take
                if q[0][0] <= 1e-9:
                    q.pop(0)
            proceeds = float(r["cash_in"])
            pnl = proceeds - cost
            if cost > 0:
                rr = pnl / cost
                if pnl >= 0:
                    wins += 1
                    win_ret += rr
                else:
                    losses += 1
                    loss_ret += rr
    n = wins + losses
    return {
        "closed": n, "win_rate": wins / n if n else None,
        "avg_win": win_ret / wins if wins else None,
        "avg_loss": loss_ret / losses if losses else None,
    }


def _kpi_box(items):
    return '<div class="kpis">' + "".join(kpi(*x) for x in items) + "</div>"


def _nav_chart(series, acc_ids, labels):
    W, H, L, R, T, B = 680, 230, 48, 16, 14, 26
    if not series:
        return '<p class="note">尚无净值记录（模拟盘尚未建仓或刚初始化）。</p>'
    vals = [1.0]
    for s in series:
        for aid in acc_ids:
            v = (s["accounts"].get(aid) or {}).get("total_nav")
            if v is not None:
                vals.append(v)
    lo, hi = min(vals), max(vals)
    pad = max((hi - lo) * 0.15, 0.015)
    lo -= pad
    hi += pad
    n = len(series)
    pw, ph = W - L - R, H - T - B

    def X(i):
        return L + (pw / 2.0 if n == 1 else pw * i / (n - 1))

    def Y(v):
        return T + (1 - (v - lo) / (hi - lo)) * ph

    out = ['<svg viewBox="0 0 %d %d" width="100%%" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="组合净值曲线">' % (W, H)]
    for k in range(4):
        v = lo + (hi - lo) * k / 3.0
        y = Y(v)
        out.append('<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" stroke="#1d222a" stroke-width="1"/>' % (L, y, W - R, y))
        out.append('<text x="%d" y="%.1f" fill="#6b7382" font-size="10" text-anchor="end">%.3f</text>' % (L - 6, y + 3, v))
    if n >= 2:
        for idx in sorted({0, n // 2, n - 1}):
            anchor = "start" if idx == 0 else ("end" if idx == n - 1 else "middle")
            out.append('<text x="%.1f" y="%d" fill="#6b7382" font-size="10" text-anchor="%s">%s</text>' % (X(idx), H - 8, anchor, series[idx]["run_date"][5:]))
    for aid, color in (("ai_free", COLORS["ai_free"]), ("signal_bot", COLORS["signal_bot"]), ("buy_hold", COLORS["buy_hold"])):
        if aid not in acc_ids:
            continue
        pts = []
        for i, s in enumerate(series):
            v = (s["accounts"].get(aid) or {}).get("total_nav")
            if v is not None:
                pts.append("%.1f,%.1f" % (X(i), Y(v)))
        if n >= 2 and len(pts) >= 2:
            out.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="2"/>' % (" ".join(pts), color))
        if pts:
            lastp = pts[-1].split(",")
            out.append('<circle cx="%s" cy="%s" r="3.5" fill="%s"/>' % (lastp[0], lastp[1], color))
    out.append("</svg>")
    legend = '<div class="legend">' + "".join(
        '<span><span class="sw" style="background:%s"></span>%s</span>' % (c, e(labels[a])) for a, c in COLORS.items() if a in acc_ids
    ) + "</div>"
    return '<div class="chart">' + legend + "".join(out) + "</div>"


def _nav_of(s, aid):
    return (s["accounts"].get(aid) or {}).get("total_nav", 1.0)


def _period_stats(pcfg, series, ledger, key_fn):
    groups = []
    for s in series:
        k = key_fn(s["run_date"])
        if groups and groups[-1][0] == k:
            groups[-1][1].append(s)
        else:
            groups.append((k, [s]))
    prev_end = {}
    out = []
    for k, pts in groups:
        d0, d1 = pts[0]["run_date"], pts[-1]["run_date"]
        row = {"key": k, "start": d0, "end": d1}
        for a in pcfg["accounts"]:
            aid = a["id"]
            base = prev_end.get(aid, 1.0)
            end = _nav_of(pts[-1], aid)
            row[aid] = {"ret": end / base - 1, "end_nav": end, "base_nav": base,
                        "dd": _max_dd([base] + [_nav_of(p, aid) for p in pts])}
            prev_end[aid] = end
        wins_rows = [r for r in ledger if r.get("status") == "filled" and d0 <= r.get("recorded_run_date", "") <= d1]
        row["trades"] = len(wins_rows)
        row["fee_disp"] = sum(_fee_disp(pcfg, r) for r in wins_rows)
        out.append(row)
    return list(reversed(out))


def _wk_key(dstr):
    iso = date.fromisoformat(dstr).isocalendar()
    return "%04d-W%02d" % (iso[0], iso[1])


def _period_table(pcfg, rows):
    hdr = [("周期", 0), ("区间", 0)]
    for a in pcfg["accounts"]:
        hdr.append((a["label"][:8] + "收益", 0))
    hdr += [("AI最大回撤", 0), ("成交笔数", 0), ("费用(折算)", 0)]
    body = []
    for r in rows:
        line = ['<span class="mono">%s</span>' % e(r["key"]), '<span class="mono faint">%s ~ %s</span>' % (e(r["start"][5:]), e(r["end"][5:]))]
        for a in pcfg["accounts"]:
            v = r[a["id"]]["ret"]
            cls = "up" if v > 0 else ("down" if v < 0 else "flatc")
            line.append('<span class="mono %s">%s</span>' % (cls, pct(v, 2)))
        line.append('<span class="mono">%s</span>' % pct(r["ai_free"]["dd"], 2))
        line.append('<span class="mono">%d</span>' % r["trades"])
        line.append('<span class="mono">%.2f</span>' % r["fee_disp"])
        body.append(line)
    if not body:
        return '<p class="note">暂无净值数据。</p>'
    return table(hdr, body)


def _acc_stats(pcfg, series, ledger):
    den = _den_disp(pcfg)
    out = []
    for a in pcfg["accounts"]:
        aid = a["id"]
        navs = [1.0] + [_nav_of(s, aid) for s in series]
        nav = navs[-1]
        fills = [r for r in ledger if r.get("account") == aid and r.get("status") == "filled"]
        fee = sum(_fee_disp(pcfg, r) for r in fills)
        turn = sum(_gross_disp(pcfg, r) for r in fills) / den if den else 0.0
        fs = _fifo_stats(ledger, aid, pcfg["display_fx"])
        out.append({
            "id": aid, "label": a["label"], "nav": nav, "ret": nav - 1,
            "dd": _max_dd(navs), "fills": len(fills), "fee": fee, "turn": turn,
            "win_rate": fs["win_rate"], "closed": fs["closed"],
        })
    return out


def _position_rows(pcfg, cfg):
    st = PF.current_state(pcfg)
    ohlc = C.collect_ohlc(C.list_snapshot_dates())
    last_close, last_bar, _ = PF._latest_prices(ohlc)
    tmap = {t["code"]: t for t in PF.tradable_targets(cfg)}
    rows = []
    for a in pcfg["accounts"]:
        aid = a["id"]
        for code in [t["code"] for t in PF.tradable_targets(cfg)]:
            q = st[aid]["pos"].get(code, 0.0)
            if q <= 1e-9:
                continue
            t = tmap[code]
            px = last_close.get(code) or 0.0
            mv = q * px
            cb = st[aid]["cost"].get(code, 0.0)
            pnl = (mv / cb - 1) if cb > 0 else None
            cls = "up" if (pnl or 0) > 0 else ("down" if (pnl or 0) < 0 else "flatc")
            rows.append([
                e(a["label"]), e(t["name"]) + ' <span class="mono faint">%s</span>' % e(code),
                e(t["category"]), '<span class="mono">%s</span>' % round(q, 4),
                '<span class="mono">%s</span>' % round(px, 3),
                '<span class="mono">%s</span>' % round(mv, 0),
                '<span class="mono %s">%s</span>' % (cls, pct(pnl, 1) if pnl is not None else "—"),
            ])
    hdr = [("账户", 0), ("标的", 0), ("分类", 0), ("数量", 0), ("现价", 0), ("市值(本币)", 0), ("浮盈亏(含费)", 0)]
    return table(hdr, rows) if rows else '<p class="note">当前全部账户均为空仓（等待首个开盘成交）。</p>'


def _fills_table(pcfg, rows):
    body = []
    for r in reversed(rows):
        st = r.get("status")
        tag = {"filled": '<span class="tag ok">成交</span>', "noop": '<span class="tag void">无需调</span>',
               "skipped": '<span class="tag miss">跳过</span>', "superseded": '<span class="tag void">被替代</span>'}.get(st, st)
        side = ('<span class="up">买</span>' if r.get("side") == "buy" else '<span class="down">卖</span>') if r.get("side") else "—"
        cost_tx = (r.get("fee", 0) + r.get("tax", 0)) if st == "filled" else None
        extra = r.get("reason", "")
        if st == "filled" and r.get("realized") is not None:
            extra = "实现盈亏 %.1f" % r["realized"]
        body.append([
            '<span class="mono faint">%s</span>' % e(r.get("recorded_run_date", "")[5:]),
            '<span class="mono">%s</span>' % e(r.get("exec_bar_date", "") or "—"),
            e(r.get("account", "")), '<span class="mono">%s</span>' % e(r.get("code", "")),
            side, '<span class="mono">%s</span>' % (r.get("qty", "—") if st == "filled" else "—"),
            '<span class="mono">%s</span>' % (r.get("open", "—") if st == "filled" else "—"),
            '<span class="mono">%s</span>' % (r.get("price", "—") if st == "filled" else "—"),
            '<span class="mono">%s</span>' % ("%.2f" % cost_tx if cost_tx is not None else "—"),
            tag + (' <span class="faint">%s</span>' % e(extra) if extra else ""),
        ])
    hdr = [("记录日", 0), ("成交bar", 0), ("账户", 0), ("标的", 0), ("方向", 0), ("数量", 0), ("开盘", 0), ("成交价", 0), ("费+税(本币)", 0), ("状态/说明", 0)]
    return table(hdr, body) if body else '<p class="note">暂无订单记录。</p>'


def _links_bar(active=""):
    items = [("index.html", "总览", "idx"), ("daily.html", "日结", "daily"), ("weekly.html", "周结", "weekly"), ("monthly.html", "月结", "monthly")]
    return '<p class="note">' + " ｜ ".join(
        ('<b>%s</b>' % e(t)) if k == active else ('<a href="%s">%s</a>' % (u, e(t))) for u, t, k in items
    ) + "</p>"


def _fee_table(pcfg):
    rows = []
    for k, v in pcfg["fees"].items():
        rows.append([
            e(k), '<span class="mono">%.3f%%</span>' % (v["commission_rate"] * 100),
            '<span class="mono">%.2f</span>' % v["min_commission"],
            '<span class="mono">%.2f%%</span>' % (v["tax_buy"] * 100),
            '<span class="mono">%.2f%%</span>' % (v["tax_sell"] * 100),
            '<span class="mono">%d bps</span>' % v["slippage_bps"],
        ])
    return table([("费率组", 0), ("佣金率", 0), ("最低佣金", 0), ("买入税费", 0), ("卖出税费", 0), ("滑点", 0)], rows)


def write_all():
    pcfg = PF.load_pcfg()
    cfg = C.load_cfg()
    series = PF.load_nav_series()
    ledger = PF.read_jsonl(C.p("portfolio", "ledger.jsonl"))
    labels = {a["id"]: a["label"] for a in pcfg["accounts"]}

    # index
    parts = []
    parts.append('<div class="hero"><h1>AI 模拟盘 · 跨市场组合<span class="ver">规则 %s</span></h1>'
                 "<p><b>全部为非真实交易的模拟盘记录</b>。AI 只给出目标权重，纯代码引擎按「锚定日后第一根日线开盘价」成交，"
                 "扣除滑点与费用、遵守整手与涨跌停约束。账本只追加，预测方向与组合收益分开评价。</p>"
                 '<p class="note"><a href="https://github.com/Unclecheng-li/market-predict-daily/blob/main/RULES_PORTFOLIO.md">完整成交与记账合同（RULES_PORTFOLIO.md）→</a></p></div>' % e(pcfg["rules_version"]))
    parts.append(_links_bar("idx"))
    stats = _acc_stats(pcfg, series, ledger)
    bh_ret = next((s["ret"] for s in stats if s["id"] == "buy_hold"), 0.0)
    for s in stats:
        extra = "相对等权持有基准超额 %s" % pct(s["ret"] - bh_ret, 2) if s["id"] != "buy_hold" else "同池等权基准"
        parts.append('<h2 class="sec">%s</h2>' % e(s["label"]))
        parts.append(_kpi_box([
            ("当前净值", "%.4f" % s["nav"], extra),
            ("累计收益率", pct(s["ret"], 2), "初始各币种资金见下表"),
            ("最大回撤", pct(s["dd"], 2), "按观察日净值序列"),
            ("累计费用(折算)", "%.2f" % s["fee"], "含滑点外的佣金与税费"),
            ("累计换手率", pct(s["turn"], 1), "成交额 / 初始折算资产"),
        ]))
    parts.append('<h2 class="sec">净值曲线（三账户对比）</h2>')
    parts.append(_nav_chart(series, [a["id"] for a in pcfg["accounts"]], labels))
    if not series:
        parts.append('<p class="faint">首个窗口期决策锁定后生成初始净值 1.0，随后每日按最新可得收盘价估值。</p>')

    # sub ledgers table
    subrows = []
    last_acc = series[-1]["accounts"] if series else {}
    for a in pcfg["accounts"]:
        sub = ((last_acc.get(a["id"]) or {}).get("sub") or {})
        for ccy in ("CNY", "HKD", "USD"):
            init = pcfg["initial_cash"][ccy]
            d = sub.get(ccy) or {"cash": init, "market_value": 0.0, "equity": float(init), "ret": 0.0}
            subrows.append([
                e(a["label"]), e(ccy), '<span class="mono">%.0f</span>' % d["cash"],
                '<span class="mono">%.0f</span>' % d["market_value"], '<span class="mono">%.0f</span>' % d["equity"],
                '<span class="mono %s">%s</span>' % ("up" if d["ret"] > 0 else ("down" if d["ret"] < 0 else "flatc"), pct(d["ret"], 2)),
            ])
    parts.append('<h2 class="sec">本币子账本（收益不被汇率波动污染）</h2>')
    parts.append(table([("账户", 0), ("币种", 0), ("现金(本币)", 0), ("市值(本币)", 0), ("权益(本币)", 0), ("本币累计收益", 0)], subrows))

    parts.append('<h2 class="sec">当前持仓</h2>')
    parts.append(_position_rows(pcfg, cfg))

    parts.append('<h2 class="sec">日结（最近 10 期）</h2><p class="note"><a href="daily.html">查看全部日结 →</a></p>')
    parts.append(_period_table(pcfg, _period_stats(pcfg, series, ledger, lambda x: x)[:10]))
    parts.append('<h2 class="sec">周结（最近 4 期）</h2><p class="note"><a href="weekly.html">查看全部周结 →</a></p>')
    parts.append(_period_table(pcfg, _period_stats(pcfg, series, ledger, _wk_key)[:4]))
    parts.append('<h2 class="sec">月结（最近 3 期）</h2><p class="note"><a href="monthly.html">查看全部月结 →</a></p>')
    parts.append(_period_table(pcfg, _period_stats(pcfg, series, ledger, lambda x: x[:7])[:3]))

    parts.append('<h2 class="sec">最近订单与成交记录（最近 40 条）</h2>')
    parts.append(_fills_table(pcfg, ledger[-40:]))

    parts.append('<h2 class="sec">费率与口径参数（假设值，非实时税费建议）</h2>')
    parts.append(_fee_table(pcfg))
    parts.append('<ul class="rules"><li>成交：订单在锚定日之后第一根日线开盘价成交（买入加滑点、卖出减滑点）；上一笔未成交订单若被更晚决策替代则记 superseded，不补单。</li>'
                 '<li>A股整手 100 股（ETF 100 份）；港股手数按配置；美股/加密允许碎股；A股个股开盘涨停不买、开盘跌停不卖（模型近似），当日作废不顺延。</li>'
                 '<li>价格为前复权序列，等价于分红再投资，不单独派发现金分红。</li>'
                 '<li>估值：各标的取最新可得收盘价（A/HK 为当日收盘、美股为上一收盘、加密为最近 UTC 收盘），跨市场时点差异按观察日口径对齐。</li>'
                 '<li>展示总净值使用固定参考汇率（CNY 1 / HKD %s / USD %s），本币收益率单独列示。</li></ul>'
                 % (e(pcfg["display_fx"]["HKD"]), e(pcfg["display_fx"]["USD"])))
    C.write_text(C.p("portfolio", "index.html"), shell("AI 模拟盘 · 组合总览", "".join(parts), prefix="../", active="portfolio"))

    for fname, title, active, keyfn, desc in [
        ("daily.html", "模拟盘日结", "daily", lambda x: x, "按观察日（快照日期）统计各账户日收益；首日收益相对初始净值 1.0。"),
        ("weekly.html", "模拟盘周结", "weekly", _wk_key, "按 ISO 周汇总区间收益（期末净值 / 上期期末净值 − 1），非日收益简单相加。"),
        ("monthly.html", "模拟盘月结", "monthly", lambda x: x[:7], "按自然月汇总区间收益、回撤与费用。"),
    ]:
        rows = _period_stats(pcfg, series, ledger, keyfn)
        body = ('<div class="hero"><h1>%s<span class="ver">%s</span></h1><p>%s</p></div>'
                % (e(title), e(pcfg["rules_version"]), e(desc)))
        body += _links_bar(active)
        body += _period_table(pcfg, rows)
        body += '<h2 class="sec">区间订单明细（全部）</h2>' + _fills_table(pcfg, ledger[-150:])
        body += '<p class="pager"><a href="index.html">← 返回模拟盘总览</a><span></span></p>'
        C.write_text(C.p("portfolio", fname), shell(title, body, prefix="../", active="portfolio"))






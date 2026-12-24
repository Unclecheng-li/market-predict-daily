# -*- coding: utf-8 -*-
"""Page builders + write_all entry."""
from datetime import date, timedelta

from common import (
    target_map, list_snapshot_dates, list_pred_dates,
    load_snapshot, load_prediction, load_results, summarize, write_text, p,
)
from reports import (
    shell, kpi_row, chart_svg, table, target_rows_by_target, bucket_rows,
    breadth_html, snapshot_table, pill, outcome_html, hit_html, pct, e, acc_html,
)


def _day_summary(rows):
    dec = [r for r in rows if not r.get("void")]
    if not dec:
        return "无结算"
    hits = sum(1 for r in dec if r["hit"])
    return "%d 中 %d · %s" % (len(dec), hits, pct(hits / len(dec), 1, False))


def _target_hdr():
    return [("标的", 0), ("代码", 0), ("分类", 0), ("已结算", 0), ("命中", 0), ("AI", 0), ("常数看涨", 0), ("动量", 0), ("Brier", 0)]


def _pred_detail_table(pred_date, doc, results, latest_snap, tmap):
    rmap = {(r["pred_date"], r["target"]): r for r in results}
    rows = []
    for pr in doc.get("predictions") or []:
        code = pr["target"]
        t = tmap.get(code, {"name": code, "category": ""})
        ref = pr.get("ref_bar_date") or pred_date
        hit_row = rmap.get((pred_date, code))
        if hit_row:
            st_html = outcome_html(hit_row) + " " + hit_html(hit_row) + ' <span class="faint mono">(%s)</span>' % e(hit_row["resolve_date"][5:])
        else:
            lb = ((latest_snap.get("targets") or {}).get(code) or {}).get("bar_date") or latest_snap.get("run_date") or "—"
            st_html = '<span class="tag void">待结算</span> <span class="faint mono">(最新bar %s)</span>' % e(lb)
        rows.append([
            e(t["name"]) + ' <span class="mono faint">%s</span>' % e(code),
            e(t.get("category", "")),
            '<span class="mono">%s</span>' % e(ref),
            pill(pr["direction"]),
            '<span class="mono">%s</span>' % pct(pr["prob"], 0, False),
            st_html,
            '<span class="mut">%s</span>' % e(pr.get("reason", "")),
        ])
    hdr = [("标的", 0), ("分类", 0), ("锚定日", 0), ("方向", 0), ("置信度", 0), ("结算结果 / 进度", 0), ("理由", 0)]
    return table(hdr, rows)


def daily_page(R, snaps, preds, by_resolve, results_all, cfg):
    tmap = target_map(cfg)
    snap = load_snapshot(R)
    i = snaps.index(R)
    prev_d = snaps[i - 1] if i > 0 else None
    next_d = snaps[i + 1] if i + 1 < len(snaps) else None
    doc = preds.get(R)
    settled = by_resolve.get(R, [])
    upto = [r for r in results_all if r["resolve_date"] <= R]
    S = summarize(upto, cfg)

    parts = []
    parts.append(
        '<div class="hero"><h1>市场预测日报 · %s<span class="ver">规则 %s</span></h1>'
        "<p>T 日盘后锁定下一交易日的涨跌方向与概率，T+1 收盘由行情数据自动判分。预测只追加、不回溯修改。</p></div>"
        % (e(R), e(cfg.get("rules_version")))
    )

    # 1) today's settlement
    parts.append('<h2 class="sec">今日结算 · %s 收盘</h2>' % e(R))
    if settled:
        rows = []
        for r in settled:
            t = tmap.get(r["target"], {"name": r["target"], "category": ""})
            rows.append([
                e(t["name"]) + ' <span class="mono faint">%s</span>' % e(r["target"]),
                '<a class="mono" href="%s.html">%s</a>' % (e(r["pred_date"]), e(r["pred_date"][5:])),
                pill(r["direction"]),
                '<span class="mono">%s</span>' % pct(r["prob"], 0, False),
                outcome_html(r),
                hit_html(r),
                '<span class="mut">%s</span>' % e(r.get("reason", "")),
            ])
        hdr = [("标的", 0), ("预测日", 0), ("预测", 0), ("概率", 0), ("实际涨跌", 0), ("结果", 0), ("预测理由", 0)]
        parts.append(table(hdr, rows))
        parts.append('<p class="faint">阈值按市场/类别设定（A股指数/ETF ±0.3%、A股个股 ±0.5%、港股/美股 ±0.8%、加密 ±1.0%），区间内记平盘不计分。实际涨跌 = 结算bar收盘 / 锚定bar收盘 − 1。</p>')
    else:
        parts.append('<p class="note">今日无到期结算（首日或休市）。</p>')

    # 2) predictions anchored at each market's latest completed bar
    parts.append('<h2 class="sec">盘后预测明细（文件日期 %s · 各标的按自身锚定日结算）</h2>' % e(R))
    if doc and doc.get("predictions"):
        if doc.get("market_summary"):
            parts.append('<p class="note"><b>市场判断</b>：%s</p>' % e(doc["market_summary"]))
        latest_snap = load_snapshot(snaps[-1]) or {}
        parts.append(_pred_detail_table(R, doc, results_all, latest_snap, tmap))
        notes = doc.get("evidence_notes") or []
        if notes:
            parts.append('<p class="faint">外部线索：%s</p>' % e("；".join(notes)))
        parts.append(
            '<p class="faint">锁定于 %s · 哈希 %s… · 前序 %s… · 模型 %s</p>'
            % (e(doc.get("locked_at", "")), e(str(doc.get("hash", ""))[:12]), e(str(doc.get("prev_hash", ""))[:12]), e(doc.get("model", "")))
        )
    else:
        parts.append('<p class="note">本日预测尚未生成或尚未锁定。</p>')

    # 3) market snapshot
    parts.append('<h2 class="sec">当日市场快照</h2>')
    parts.append(breadth_html(snap))
    parts.append(snapshot_table(snap, cfg))

    # 4) cumulative
    parts.append('<h2 class="sec">累计战绩（截至 %s）</h2>' % e(R))
    parts.append(kpi_row(S))
    parts.append(chart_svg(S["cum"]))
    parts.append('<p class="faint"><a href="../index.html">查看完整统计与存档 →</a></p>')

    pager = '<div class="pager"><span>%s</span><span>%s</span></div>' % (
        ('<a href="%s.html">← %s</a>' % (e(prev_d), e(prev_d))) if prev_d else "<span></span>",
        ('<a href="%s.html">%s →</a>' % (e(next_d), e(next_d))) if next_d else "<span></span>",
    )
    parts.append(pager)
    return shell("市场预测日报 · " + R, "".join(parts), prefix="../", active="")


def _week_parts(prefix_dates, snaps, preds, by_resolve, cfg):
    parts = []
    parts.append('<h3 class="sub">本周交易日</h3>')
    rows = []
    for d in prefix_dates:
        rows.append([
            '<a class="mono" href="../daily/%s.html">%s</a>' % (e(d), e(d)),
            e(_day_summary(by_resolve.get(d, []))),
            "已锁定" if (preds.get(d) or {}).get("hash") else "—",
        ])
    parts.append(table([("日期", 0), ("结算", 0), ("当日预测", 0)], rows))
    return "".join(parts)


def index_page(snaps, preds, by_resolve, results, cfg):
    S = summarize(results, cfg)
    parts = []
    parts.append(
        '<div class="hero"><h1>市场预测日报<span class="ver">规则 %s</span></h1>'
        "<p>每天盘后让 AI 对固定标的池给出下一交易日的涨跌方向与概率，次日用行情数据自动判分。"
        "累计命中率、概率校准与三条基线同屏对比，预测只追加、不可回溯修改。</p></div>"
        % e(cfg.get("rules_version"))
    )
    parts.append(kpi_row(S))
    pred_dates = sorted([d for d in preds if preds.get(d) and preds[d].get("predictions")])
    latest_snap = load_snapshot(snaps[-1]) if snaps else {}
    tmap = target_map(cfg)
    if pred_dates:
        pd_latest = pred_dates[-1]
        parts.append('<h2 class="sec">最新一期预测明细（文件日期 %s，共 %d 标的）<a style="font-size:12px;margin-left:10px" href="daily/%s.html">日报页 →</a></h2>'
                     % (e(pd_latest), len(preds[pd_latest]["predictions"]), e(pd_latest)))
        parts.append(_pred_detail_table(pd_latest, preds[pd_latest], results, latest_snap or {}, tmap))
        shifted = []
        for d in pred_dates:
            doc_d = preds[d]
            cn_ref = next((x.get("ref_bar_date") for x in doc_d["predictions"] if x["target"] == "000300"), None)
            if cn_ref and cn_ref != d and d != "2026-12-21":
                shifted.append("%s(A股锚定%s)" % (d, cn_ref))
        if shifted:
            parts.append('<p class="faint">数据说明：以下早期记录由非盘后窗口的补跑任务生成，文件日期与 A 股锚定 bar 不一致：%s。所有锁定预测均不删改，统一按各自锚定 bar 的下一根日线如实结算；自管道修复后 run_date=A股锚定日，并启用 15:40–19:00 门禁。</p>' % e("、".join(shifted)))
    parts.append(chart_svg(S["cum"]))
    parts.append('<p class="faint">横轴为结算顺序（每个点 = 一条已结算预测）；纵轴为累计命中率。平盘（±阈值内）不计入。</p>')

    parts.append('<h2 class="sec">分标的战绩</h2>')
    parts.append(table(_target_hdr(), target_rows_by_target(S, cfg)))

    parts.append('<h2 class="sec">概率校准</h2>')
    parts.append(table([("隐含收涨概率 P(up) 区间", 0), ("条数", 0), ("已结算", 0), ("平均概率", 0), ("实际收涨占比", 0)], bucket_rows(S)))
    parts.append('<p class="faint">若模型说 70% 时实际约有 70% 收涨，说明概率是校准的；偏离越大越不可信。</p>')

    # archive
    parts.append('<h2 class="sec">日结存档</h2>')
    drow = []
    for R in reversed(snaps):
        rows_r = by_resolve.get(R, [])
        extra = ""
        if rows_r:
            dec = [r for r in rows_r if not r.get("void")]
            extra = "结算：" + _day_summary(rows_r)
        drow.append(
            '<div class="arow"><span class="d mono"><a href="daily/%s.html">%s</a></span><span class="m">%s</span><span class="x faint">%s</span></div>'
            % (e(R), e(R), e(extra), "已发布预测" if (preds.get(R) or {}).get("hash") else "")
        )
    parts.append('<div class="arch">' + "".join(drow) + "</div>")

    weeks = sorted({_wk(s)[0] for s in snaps} | {_wk(r["resolve_date"])[0] for r in results}, reverse=True)
    wrow = []
    for wk in weeks:
        sub = [r for r in results if _wk(r["resolve_date"])[0] == wk]
        wrow.append(
            '<div class="arow"><span class="d mono"><a href="weekly/%s.html">%s</a></span><span class="m">%s</span><span class="x faint">%s</span></div>'
            % (e(wk), e(wk), e(_period_range_text(wk)), e(_day_summary(sub) if sub else "暂无结算"))
        )
    parts.append('<h2 class="sec">周结</h2><div class="arch">' + "".join(wrow) + "</div>")

    months = sorted({s[:7] for s in snaps} | {r["resolve_date"][:7] for r in results}, reverse=True)
    mrow = []
    for mo in months:
        sub = [r for r in results if r["resolve_date"][:7] == mo]
        mrow.append(
            '<div class="arow"><span class="d mono"><a href="monthly/%s.html">%s</a></span><span class="m">月结</span><span class="x faint">%s</span></div>'
            % (e(mo), e(mo), e(_day_summary(sub) if sub else "暂无结算"))
        )
    parts.append('<h2 class="sec">月结</h2><div class="arch">' + "".join(mrow) + "</div>")

    # rules
    parts.append('<h2 class="sec" id="rules">规则速览</h2><ul class="rules">')
    rules = [
        "目标池固定 23 个：A股指数×3、黄金、房地产、A股 AI/半导体×4、港股×4、美股×8、加密×2，不临时换标的。",
        "每个标的以各自市场最新已完成交易日 bar_date 为锚，预测其下一个交易日收盘相对锚日收盘的方向。",
        "平盘阈值：A股指数/ETF ±0.3%、A股个股 ±0.5%、港股 ±0.8%、美股 ±0.8%、加密 ±1.0%；区间内记平盘（void 不计分）。",
        "每个交易日盘后对每个标的输出 direction∈{up,down} 与 prob=方向置信度（自评正确概率，0.5–0.95），写入预测文件。",
        "结算：T+1 收盘 / T 日收盘 − 1 为实际涨跌（各市场取各自下一个交易日）。",
        "命中 = 预测方向与实际方向一致；隐含 P(收涨)=prob（看涨）或 1−prob（看跌）；Brier = (P(收涨) − 1{实际收涨})²。",
        "基线：常数看涨、动量（预测日涨跌延续），与 AI 在完全相同的非平盘样本上比较。",
        "防篡改：预测文件写入后锁定，按日以 sha256 串联成哈希链；结算结果只追加到 data/results.jsonl。",
        "判分规则提前公开写在 RULES.md，预测生成者无权改规则、无权重算分数。",
    ]
    parts.extend('<li>%s</li>' % e(x) for x in rules)
    parts.append('</ul>')
    parts.append('<p class="faint"><a href="%s/blob/main/RULES.md">完整规则与判分合同（RULES.md）</a></p>' % "https://github.com/Unclecheng-li/market-predict-daily")

    return shell("市场预测日报", "".join(parts), prefix="", active="home")


def _wk(dstr):
    iso = date.fromisoformat(dstr).isocalendar()
    return "%04d-W%02d" % (iso[0], iso[1]), iso


def _week_bounds(wk):
    y, w = int(wk[:4]), int(wk[6:8])
    mon = date.fromisocalendar(y, w, 1)
    return mon, mon + timedelta(days=6)


def _period_range_text(wk):
    mon, sun = _week_bounds(wk)
    return "%s ~ %s" % (mon.strftime("%m-%d"), sun.strftime("%m-%d"))


def week_page(wk, snaps, preds, by_resolve, results, cfg):
    mon, sun = _week_bounds(wk)
    start, end = mon.isoformat(), sun.isoformat()
    sub = [r for r in results if start <= r["resolve_date"] <= end]
    s_snaps = [s for s in snaps if start <= s <= end]
    S = summarize(sub, cfg)
    parts = []
    parts.append(
        '<div class="hero"><h1>周结 · %s 年第 %d 周 <span class="ver">%s ~ %s</span></h1>'
        "<p>本周所有已结算预测的聚合统计（周结为日结的汇总，不是独立的周度预测）。</p></div>"
        % (e(wk[:4]), int(wk[6:8]), e(start), e(end))
    )
    parts.append(kpi_row(S))
    parts.append('<h2 class="sec">分标的战绩（本周）</h2>')
    parts.append(table(_target_hdr(), target_rows_by_target(S, cfg)))
    parts.append('<h2 class="sec">概率校准（本周）</h2>')
    parts.append(table([("隐含收涨概率 P(up) 区间", 0), ("条数", 0), ("已结算", 0), ("平均概率", 0), ("实际收涨占比", 0)], bucket_rows(S)))
    if s_snaps:
        parts.append('<h2 class="sec">本周报告</h2>')
        parts.append(_week_parts(s_snaps, snaps, preds, by_resolve, cfg))
    parts.append('<p class="pager"><a href="../index.html">← 返回首页</a><span></span></p>')
    return shell("周结 " + wk, "".join(parts), prefix="../", active="")


def month_page(mo, snaps, preds, by_resolve, results, cfg):
    sub = [r for r in results if r["resolve_date"][:7] == mo]
    s_snaps = [s for s in snaps if s[:7] == mo]
    S = summarize(sub, cfg)
    parts = []
    parts.append(
        '<div class="hero"><h1>月结 · %s <span class="ver">月度聚合</span></h1>'
        "<p>本月所有已结算预测的聚合统计（月结为日结的汇总，不是独立的月度预测）。</p></div>" % e(mo)
    )
    parts.append(kpi_row(S))
    parts.append('<h2 class="sec">分标的战绩（本月）</h2>')
    parts.append(table(_target_hdr(), target_rows_by_target(S, cfg)))
    parts.append('<h2 class="sec">概率校准（本月）</h2>')
    parts.append(table([("隐含收涨概率 P(up) 区间", 0), ("条数", 0), ("已结算", 0), ("平均概率", 0), ("实际收涨占比", 0)], bucket_rows(S)))
    if s_snaps:
        parts.append('<h2 class="sec">本月报告</h2>')
        parts.append(_week_parts(s_snaps, snaps, preds, by_resolve, cfg))
    parts.append('<p class="pager"><a href="../index.html">← 返回首页</a><span></span></p>')
    return shell("月结 " + mo, "".join(parts), prefix="../", active="")


def write_all(cfg):
    snaps = list_snapshot_dates()
    preds = {d: (load_prediction(d) or {}) for d in list_pred_dates()}
    results = load_results()
    by_resolve = {}
    for r in results:
        by_resolve.setdefault(r["resolve_date"], []).append(r)

    for R in snaps:
        write_text(p("daily", R + ".html"), daily_page(R, snaps, preds, by_resolve, results, cfg))
    write_text(p("index.html"), index_page(snaps, preds, by_resolve, results, cfg))

    weeks = sorted({_wk(s)[0] for s in snaps} | {_wk(r["resolve_date"])[0] for r in results})
    for wk in weeks:
        write_text(p("weekly", wk + ".html"), week_page(wk, snaps, preds, by_resolve, results, cfg))

    months = sorted({s[:7] for s in snaps} | {r["resolve_date"][:7] for r in results})
    for mo in months:
        write_text(p("monthly", mo + ".html"), month_page(mo, snaps, preds, by_resolve, results, cfg))

    return {"snapshots": len(snaps), "predictions": len(preds), "results": len(results), "weeks": len(weeks), "months": len(months)}

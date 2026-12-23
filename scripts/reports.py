# -*- coding: utf-8 -*-
"""Static HTML report builder: daily / weekly / monthly pages + index."""
import html
from datetime import date, timedelta

from common import (
    load_cfg, target_map, list_snapshot_dates, list_pred_dates,
    load_snapshot, load_prediction, load_results, summarize,
    write_text, p,
)

GH = "https://github.com/Unclecheng-li/market-predict-daily"
DISCLAIMER = (
    "本页所有预测均为公开数据驱动的自动化实验记录，不构成投资建议。"
    "市场有风险，投资需谨慎。过往表现不预示未来收益。"
)


def e(s):
    return html.escape("" if s is None else str(s))


def pct(x, d=1, sign=True):
    if x is None:
        return "—"
    v = x * 100
    if sign:
        return ("%+." + str(d) + "f%%") % v
    return ("%." + str(d) + "f%%") % v


def price(x):
    if x is None:
        return "—"
    return "%.3f" % x if x < 100 else "%.2f" % x


def money(x):
    if x is None:
        return "—"
    return ("%.2f 亿" % (x / 1e8)) if x >= 1e8 else ("%.0f 万" % (x / 1e4))


def pill(direction):
    if direction == "up":
        return '<span class="pill up">看涨</span>'
    if direction == "down":
        return '<span class="pill down">看跌</span>'
    return '<span class="pill flat">平</span>'


def outcome_html(r):
    cls = "up" if r["outcome"] == "up" else ("down" if r["outcome"] == "down" else "flatc")
    return '<span class="mono %s">%s</span>' % (cls, pct(r["ret"], 2))


def hit_html(r):
    if r.get("hit") is None or r.get("void"):
        return '<span class="tag void">平盘不计</span>'
    if r["hit"]:
        return '<span class="tag ok">命中</span>'
    return '<span class="tag miss">未中</span>'


def acc_html(a):
    return "—" if a is None else pct(a, 1, False)


def shell(title, body, prefix="", active=""):
    def nl(href, label, on=False):
        return '<a href="%s"%s>%s</a>' % (href, ' class="on"' if on else "", label)
    nav = (
        '<div class="top"><div class="brand"><span class="dot"></span>市场预测日报</div><nav>'
        + nl(prefix + "index.html", "预测首页", active == "home")
        + nl(prefix + "portfolio/index.html", "模拟盘", active == "portfolio")
        + nl(prefix + "index.html#rules", "规则")
        + nl(GH + "/blob/main/RULES.md", "判分合同")
        + nl(GH, "GitHub")
        + "</nav></div>"
    )
    foot = (
        '<div class="foot"><b>免责声明</b>：' + e(DISCLAIMER) + "</div>"
    )
    return (
        '<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        "<title>" + e(title) + "</title>"
        '<link rel="stylesheet" href="' + prefix + 'assets/style.css"></head>'
        '<body><div class="wrap">' + nav + body + foot + "</div></body></html>"
    )


def kpi(label, value, sub=""):
    s = '<div class="kpi"><div class="l">%s</div><div class="v">%s</div>%s</div>' % (
        e(label), e(value), ('<div class="s">%s</div>' % e(sub)) if sub else "")
    return s


def kpi_row(S):
    o = S["overall"]
    return '<div class="kpis">' + "".join([
        kpi("已结算", str(o["n"]), "平盘不计 %d 条" % o["void"]),
        kpi("AI 命中率", acc_html(o["acc"]), "%d / %d" % (o["hits"], o["n"]) if o["n"] else "暂无"),
        kpi("常数看涨基线", acc_html(o["acc_always_up"]), "永远猜涨"),
        kpi("动量基线", acc_html(o["acc_momentum"]), "昨日涨跌延续"),
        kpi("Brier", "—" if o["brier"] is None else "%.4f" % o["brier"], "越低越好，0.25=抛硬币"),
        kpi("平盘占比", acc_html(o["flat_rate"]), "±阈值内"),
    ]) + "</div>"


def chart_svg(cum):
    if not cum:
        return ""
    W, H, L, R, T, B = 680, 220, 46, 16, 14, 26
    vals = []
    for c in cum:
        vals.extend([c["acc"], c["acc_always_up"], c["acc_momentum"]])
    lo = max(0.0, min(vals) - 0.04)
    hi = min(1.0, max(vals) + 0.04)
    if hi - lo < 0.06:
        mid = (hi + lo) / 2
        lo = max(0.0, mid - 0.03)
        hi = min(1.0, mid + 0.03)
    n = len(cum)
    pw = W - L - R
    ph = H - T - B

    def X(i):
        return L + (pw / 2.0 if n == 1 else pw * i / (n - 1))

    def Y(v):
        return T + (1 - (v - lo) / (hi - lo)) * ph

    out = ['<svg viewBox="0 0 %d %d" width="100%%" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="累计命中率走势">' % (W, H)]
    for k in range(4):
        v = lo + (hi - lo) * k / 3.0
        y = Y(v)
        out.append('<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" stroke="#1d222a" stroke-width="1"/>' % (L, y, W - R, y))
        out.append('<text x="%d" y="%.1f" fill="#6b7382" font-size="10" text-anchor="end">%s</text>' % (L - 6, y + 3, pct(v, 0, False)))
    if n >= 2:
        for idx in sorted({0, n // 2, n - 1}):
            anchor = "start" if idx == 0 else ("end" if idx == n - 1 else "middle")
            out.append('<text x="%.1f" y="%d" fill="#6b7382" font-size="10" text-anchor="%s">%s</text>' % (X(idx), H - 8, anchor, cum[idx]["date"][5:]))
    series = [
        ("acc", "#ff5a2e", 2.2, ""),
        ("acc_always_up", "#8b94a3", 1.3, ' stroke-dasharray="4 4"'),
        ("acc_momentum", "#ffb020", 1.3, ' stroke-dasharray="2 3"'),
    ]
    for key, color, sw, dash in series:
        pts = " ".join("%.1f,%.1f" % (X(i), Y(c[key])) for i, c in enumerate(cum))
        if n >= 2:
            out.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="%s"%s/>' % (pts, color, sw, dash))
        out.append('<circle cx="%.1f" cy="%.1f" r="%s" fill="%s"/>' % (X(n - 1), Y(cum[-1][key]), "4" if key == "acc" else "3", color))
    out.append("</svg>")
    legend = (
        '<div class="legend">'
        '<span><span class="sw" style="background:#ff5a2e"></span>AI 命中率</span>'
        '<span><span class="sw" style="background:#8b94a3"></span>常数看涨基线</span>'
        '<span><span class="sw" style="background:#ffb020"></span>动量基线</span>'
        "</div>"
    )
    return '<div class="chart">' + legend + "".join(out) + "</div>"


def table(headers, rows, right_cols=()):
    """headers: list of (label, is_right); rows: list of list of html strings."""
    th = "".join('<th%s>%s</th>' % (' class="r"' if r else "", e(h)) for h, r in headers)
    body = []
    for row in rows:
        body.append("<tr>" + "".join('<td%s>%s</td>' % (' class="r"' if i in right_cols else "", c) for i, c in enumerate(row)) + "</tr>")
    return '<div class="tbl"><table><thead><tr>' + th + "</tr></thead><tbody>" + "".join(body) + "</tbody></table></div>"


def target_rows_by_target(S, cfg):
    rows = []
    for t in cfg["targets"]:
        a = S["by_target"][t["code"]]
        rows.append([
            e(t["name"]), '<span class="mono faint">%s</span>' % e(t["code"]), e(t["category"]),
            '<span class="mono">%d</span>' % a["n"],
            '<span class="mono">%d</span>' % a["hits"],
            acc_html(a["acc"]), acc_html(a["acc_always_up"]), acc_html(a["acc_momentum"]),
            "—" if a["brier"] is None else "%.4f" % a["brier"],
        ])
    return rows


def bucket_rows(S):
    rows = []
    for b in S["buckets"]:
        rows.append([
            '<span class="mono">%s</span>' % e(b["label"]),
            '<span class="mono">%d</span>' % b["rows"],
            '<span class="mono">%d</span>' % b["n"],
            pct(b["mean_prob"], 0, False) if b["mean_prob"] is not None else "—",
            pct(b["up_rate"], 0, False) if b["up_rate"] is not None else "—",
        ])
    return rows


def breadth_html(snap):
    b = snap["breadth"]
    zt = snap["limit_pool"]
    if not b:
        return (
            '<div class="kpis">'
            + kpi("涨停 / 跌停", "%s / %s" % (zt.get("zt", "—"), zt.get("dt", "—")), "涨停池家数")
            + kpi("最高连板", ("%s 板" % zt["max_streak"]) if zt.get("max_streak") is not None else "—", "情绪高度")
            + kpi("涨跌家数", "—", "当日宽度抓取失败")
            + "</div>"
        )
    return (
        '<div class="kpis">'
        + kpi("涨跌家数", "%d / %d" % (b["up"], b["down"]), "平盘 %d" % b["flat"])
        + kpi("涨停 / 跌停", "%s / %s" % (zt.get("zt", "—"), zt.get("dt", "—")), "涨停池家数")
        + kpi("最高连板", ("%s 板" % zt["max_streak"]) if zt.get("max_streak") is not None else "—", "情绪高度")
        + kpi("两市成交额", money(b.get("total_amount")), "全 A 样本合计")
        + "</div>"
    )


def snapshot_table(snap, cfg):
    rows = []
    for t in cfg["targets"]:
        if t["code"] not in snap["targets"]:
            continue
        x = snap["targets"][t["code"]]
        f = x["features"]
        rows.append([
            e(t["name"]), '<span class="mono faint">%s</span>' % e(t["code"]), e(x.get("category", t["category"])),
            '<span class="mono faint">%s</span>' % e(x.get("bar_date") or snap.get("date", "—")),
            '<span class="mono">%s</span>' % price(x["close"]),
            '<span class="mono %s">%s</span>' % ("up" if (x.get("pct") or 0) > 0 else ("down" if (x.get("pct") or 0) < 0 else "flatc"), pct(x.get("pct"), 2)),
            '<span class="mono">%s</span>' % pct(f.get("ret_5"), 1),
            '<span class="mono">%s</span>' % pct(f.get("ret_20"), 1),
            '<span class="mono">%s</span>' % (("%.0f%%" % (f["vol_20"] * 100)) if f.get("vol_20") is not None else "—"),
            '<span class="mono">%s</span>' % pct(f.get("dist_ma20"), 1),
            e("是" if f.get("above_ma20") else "否"),
            '<span class="mono">%s</span>' % money(x.get("amount")),
        ])
    hdr = [("标的", 0), ("代码", 0), ("分类", 0), ("锚定日", 0), ("收盘", 0), ("当日", 0), ("近5日", 0), ("近20日", 0), ("20日波动", 0), ("距20日线", 0), ("站上20日线", 0), ("成交额", 0)]
    return table(hdr, rows)

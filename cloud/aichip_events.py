#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AI 算力三巨头（NVDA/AVGO/MU）事件与仓位提醒 · 云端每日 08:30

数据：Nasdaq 财报日历 / 分红日历 + TradingView 美国高影响宏观 +
      Nasdaq 实时价与 52 周区间 / 1 年目标价。推送：Bark。
"""
import os
import sys
import time
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import aichip_common as ac  # noqa: E402
import notify  # noqa: E402

for _f in ("config.env", ".env"):
    _p = os.path.join(HERE, _f)
    if not os.path.exists(_p):
        continue
    with open(_p, encoding="utf-8") as _fh:
        for _line in _fh:
            _line = _line.strip()
            if not _line or _line.startswith("#") or "=" not in _line:
                continue
            _k, _v = _line.split("=", 1)
            os.environ.setdefault(_k.strip(), _v.strip())

DRY_RUN = os.environ.get("AICHIP_DRY_RUN", "").lower() in ("1", "true", "yes")
TITLE = "AI 算力三巨头事件与仓位提醒"

WATCH = {
    "NVDA": "数据中心收入与下一季指引、Blackwell/Rubin 出货节奏、毛利率",
    "AVGO": "AI 收入与下一季指引、定制 XPU/ASIC 订单、软件业务",
    "MU": "HBM 产能与价格、DRAM 合约价、下一季指引与毛利率",
}

MACRO_REPL = [
    ("Core PCE Price Index", "核心 PCE 物价"),
    ("Core Retail Sales", "核心零售销售"),
    ("Core PPI", "核心 PPI"),
    ("Retail Sales", "零售销售"),
    ("Core Inflation Rate", "核心 CPI"),
    ("Inflation Rate", "CPI"),
    ("PPI", "PPI"),
    ("CPI", "CPI"),
    ("Non Farm Payrolls", "非农就业"),
    ("Nonfarm Payrolls", "非农就业"),
    ("Unemployment Rate", "失业率"),
    ("Fed Interest Rate Decision", "美联储利率决议"),
    ("FOMC Statement", "FOMC 声明"),
    ("FOMC Press Conference", "美联储发布会"),
    ("ISM Manufacturing PMI", "ISM 制造业 PMI"),
    ("ISM Services PMI", "ISM 服务业 PMI"),
    ("JOLTS Job Openings", "JOLTS 职位空缺"),
    ("GDP Growth Rate", "GDP 增速"),
    ("Initial Jobless Claims", "初请失业金"),
    ("Michigan Consumer Sentiment", "密歇根消费者信心"),
    ("Final GDP", "GDP 终值"),
    ("GDP", "GDP"),
]


def macro_cn(name):
    n = name or ""
    for a, b in MACRO_REPL:
        n = n.replace(a, b)
    n = (n.replace("MoM", "（环比）").replace("YoY", "（同比）")
         .replace("QoQ", "（环比）").replace("m/m", "（环比）")
         .replace("q/q", "（环比）").replace("y/y", "（同比）"))
    n = n.replace(" （", "（").replace("  ", " ")
    return n.strip()


def macro_watch(names):
    s = " ".join(names).lower()
    if "ppi" in s:
        return "核心 PPI 环比、美元指数、美债收益率"
    if "cpi" in s or "pce" in s:
        return "核心通胀环比、美元指数、利率路径预期"
    if "retail sales" in s:
        return "核心零售环比、消费韧性、降息预期"
    if "payroll" in s or "claims" in s or "unemployment" in s:
        return "就业与薪资增速、美元、利率路径预期"
    if "fomc" in s or "federal funds" in s or "fed" in s:
        return "点阵图、声明措辞、鲍威尔发布会"
    if "gdp" in s:
        return "增长与核心分项、美元、利率预期"
    return "美元指数、美债收益率、利率路径预期"


def countdown(ev, now):
    dt = ev["dt"]
    d = (dt.astimezone(ac.CST).date() - now.date()).days
    if d <= 0:
        return "今天", d
    return f"T-{d}", d


def fmt_val(v, unit=""):
    if v is None:
        return "未取到"
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    s = str(v)
    if unit and not s.endswith(unit):
        s += unit
    return s


def when_text(ev):
    dt = ev["dt"]
    if ev.get("timed"):
        return dt.strftime("%m-%d %H:%M")
    return dt.strftime("%m-%d")


def build_events(now, today_et):
    events = []

    # 1) 财报
    try:
        rows = ac.fetch_earnings(today_et, days=9)
    except Exception as e:  # noqa: BLE001
        print("[earnings] fail:", e, file=sys.stderr)
        rows = []
    seen = set()
    for r in rows:
        key = (r["symbol"], r["date"], r["time"])
        if key in seen:
            continue
        seen.add(key)
        tinfo = ac.EARN_TIME.get(r["time"])
        if tinfo:
            hh, mm, label = tinfo
            dt_et = datetime(r["date"].year, r["date"].month, r["date"].day,
                             hh, mm, tzinfo=ac.ET)
            dt = dt_et.astimezone(ac.CST)
            if not (now <= dt <= now + timedelta(days=7)):
                continue
            timed = True
        else:
            label = "时间未定"
            dt = datetime(r["date"].year, r["date"].month, r["date"].day,
                          12, 0, tzinfo=ac.CST)
            if not (now.date() <= r["date"] <= (now + timedelta(days=7)).date()):
                continue
            timed = False
        events.append({
            "kind": "earnings", "symbol": r["symbol"], "dt": dt, "timed": timed,
            "label": label, "eps": r["eps"], "noests": r["noests"],
            "lastyear": r["lastyear"], "quarter": r["quarter"],
        })

    # 2) 除息
    try:
        divs = ac.fetch_dividends(today_et, days=9)
    except Exception as e:  # noqa: BLE001
        print("[dividends] fail:", e, file=sys.stderr)
        divs = []
    seen2 = set()
    for r in divs:
        key = (r["symbol"], r["date"])
        if key in seen2:
            continue
        seen2.add(key)
        d = r["date"]
        if not (now.date() <= d <= (now + timedelta(days=7)).date()):
            continue
        dt = datetime(d.year, d.month, d.day, tzinfo=ac.CST)
        events.append({
            "kind": "dividend", "symbol": r["symbol"], "dt": dt, "timed": False,
            "rate": r["rate"], "pay_date": r["pay_date"],
        })

    # 3) 美国高影响宏观
    macro_error = None
    try:
        macros = ac.fetch_macro(now, days=7)
    except Exception as e:  # noqa: BLE001
        macro_error = str(e)[:120]
        macros = []
        print("[macro] fail:", e, file=sys.stderr)
    for m in macros:
        events.append({
            "kind": "macro", "name": m["name"], "dt": m["dt"], "timed": True,
            "forecast": m["forecast"], "previous": m["previous"],
            "unit": m.get("unit") or "",
        })

    events.sort(key=lambda x: x["dt"])
    return events, macro_error


def _q(quotes, sym):
    q = quotes.get(sym) if quotes else None
    if not q:
        return "未取到"
    chg = q.get("chg")
    chg_s = f"{chg:+.2f}%" if chg is not None else "n/a"
    return f"${q['last']:.2f}（{chg_s}）"


def compose(now, events, quotes, macro_error):
    lines = [f"【{TITLE}】{now:%m-%d %H:%M}（北京时间）"]
    if not events:
        lines.append("未来 7 天无重大事件排期。")
        lines.append("■ 最新价：" + "｜".join(
            f"{s} {_q(quotes, s)}" for s in ac.SYMBOLS))
        lines.append("■ 风控提示：无重大事件期仍需留意突发消息与流动性；以上为公开信息整理，不构成投资建议。")
        return "\n".join(lines)

    lines.append("")
    lines.append("■ 未来 7 天事件日历")
    for ev in events:
        cd, d = countdown(ev, now)
        tag = "重点预警" if d <= 3 else "提前关注"
        if ev["kind"] == "earnings":
            name = f"{ev['symbol']} 财报（{ev['label']}）"
            extra = f"EPS 预期 {ev['eps']}" if ev["eps"] else ""
        elif ev["kind"] == "dividend":
            name = f"{ev['symbol']} 除息"
            rate = ev.get("rate")
            extra = f"${rate:g}" if isinstance(rate, (int, float)) else ""
        else:
            name = "美国宏观 " + macro_cn(ev["name"])
            extra = ""
            if ev.get("forecast") is not None or ev.get("previous") is not None:
                extra = (f"预期 {fmt_val(ev.get('forecast'), ev.get('unit'))}，"
                         f"前值 {fmt_val(ev.get('previous'), ev.get('unit'))}")
        line = f"· {when_text(ev)} {name}"
        if extra:
            line += f"（{extra}）"
        line += f"｜{cd}｜{tag}"
        lines.append(line)

    # 重点预警详情（<=3 天）。宏观按同一时间合并成一块。
    para = []
    groups = []
    for ev in events:
        _, d = countdown(ev, now)
        if d > 3:
            continue
        if ev["kind"] == "macro":
            key = ("macro", ev["dt"].isoformat())
            if any(g[0] == key for g in groups):
                for g in groups:
                    if g[0] == key:
                        g[1].append(ev)
                        break
            else:
                groups.append([key, [ev]])
        else:
            groups.append([("one", id(ev)), [ev]])

    for _, grp in groups:
        ev0 = grp[0]
        if ev0["kind"] == "macro":
            dt = ev0["dt"]
            names = [macro_cn(x["name"]) for x in grp]
            exps = []
            for x in grp:
                exps.append(
                    f"{macro_cn(x['name'])} 预期 "
                    f"{fmt_val(x.get('forecast'), x.get('unit'))} / 前值 "
                    f"{fmt_val(x.get('previous'), x.get('unit'))}"
                )
            para.append(f"● 美国宏观｜{dt:%m-%d %H:%M}")
            para.append("· 市场预期：" + "；".join(exps))
            para.append("· 仓位自查：当前仓位是否过重？能否承受数据公布瞬间 ±3% 波动？")
            para.append("· 情景A（保守）：数据前降低杠杆或减仓，等方向明朗。")
            para.append("· 情景B（留仓）：保留底仓+现金，数据落地后再分批应对。")
            para.append("· 落地后盯：" + macro_watch([x["name"] for x in grp]))
        elif ev0["kind"] == "earnings":
            sym = ev0["symbol"]
            para.append(f"● {sym} 财报｜{ev0['dt']:%m-%d %H:%M}（{ev0['label']}）")
            para.append(f"· 市场预期：EPS {ev0['eps'] or '未取到'}（{ev0['noests'] or '?'} 家）；去年同期 {ev0['lastyear'] or '未取到'}")
            q = quotes.get(sym) if quotes else None
            summ = ac.summary(sym)
            risk = "现价 " + _q(quotes, sym)
            if summ.get("FiftTwoWeekHighLow"):
                risk += "；52周高低 " + summ["FiftTwoWeekHighLow"]
            if summ.get("OneYrTarget"):
                risk += "；1年目标价 " + summ["OneYrTarget"]
            para.append("· 风险定价：" + risk)
            para.append(f"· 仓位自查：当前 {sym} 仓位占比多少？成本浮盈/浮亏？能否承受财报后 ±10% 跳空？")
            para.append("· 情景A（保守）：仓位偏重或浮盈较厚时，事件前适度减仓锁盈，降低单一敞口。")
            para.append("· 情景B（留仓）：仓位适中且看好中长期时，保留底仓+现金，等指引落地后再分批。")
            para.append("· 落地后盯：" + WATCH.get(sym, "指引与利润率变化"))
        elif ev0["kind"] == "dividend":
            sym = ev0["symbol"]
            rate = ev0.get("rate")
            para.append(f"● {sym} 除息｜{ev0['dt']:%m-%d}")
            para.append(f"· 除息利率：${rate:g}；除息日不改变持仓价值，但会调整期权/成本基准。")
            para.append("· 仓位自查：是否含息买入？留意到账日与税务。")

    if groups:
        lines.append("")
        lines.append("■ 重点预警")
        lines.extend(para)

    lines.append("")
    lines.append("■ 最新价：" + "｜".join(f"{s} {_q(quotes, s)}" for s in ac.SYMBOLS))
    if macro_error:
        lines.append("（美国宏观日历未取到：" + macro_error + "）")
    lines.append("■ 风控提示：以上为基于公开信息的仓位管理情景参考，不构成投资建议，请结合自身持仓与风险承受能力决策。")
    return "\n".join(lines)


def main():
    now = datetime.now(ac.CST)
    today_et = datetime.now(ac.ET).date()
    events, macro_error = build_events(now, today_et)
    try:
        qs = ac.quotes()
    except Exception as e:  # noqa: BLE001
        print("[quotes] fail:", e, file=sys.stderr)
        qs = {}
    text = compose(now, events, qs, macro_error)
    print(text)

    if DRY_RUN:
        print("[dry-run] skip push", file=sys.stderr)
        return 0

    ok = False
    results = []
    for attempt in range(3):
        results = notify.send(text, TITLE)
        if any(r[1] for r in results):
            ok = True
            break
        print(f"[notify] attempt {attempt + 1} failed: {results}", file=sys.stderr)
        time.sleep(2)
    if not ok:
        print("[notify] all attempts failed", file=sys.stderr)
        return 1
    print("[notify]", results, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())

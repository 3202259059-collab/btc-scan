#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AI 算力三巨头（NVDA/AVGO/MU）公共数据获取（纯 HTTP，无第三方依赖）"""
import json
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo

    CST = ZoneInfo("Asia/Shanghai")
    ET = ZoneInfo("America/New_York")
except Exception:  # pragma: no cover
    CST = timezone(timedelta(hours=8))
    ET = timezone(timedelta(hours=-5))

UA_JSON = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
    "Accept": "application/json",
}
UA_HTML = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
    "Accept": "text/html,application/xhtml+xml",
}

COMPANIES = [
    {"symbol": "NVDA", "en": "NVIDIA", "zh": "英伟达"},
    {"symbol": "AVGO", "en": "Broadcom", "zh": "博通"},
    {"symbol": "MU", "en": "Micron", "zh": "美光"},
]
SYMBOLS = [c["symbol"] for c in COMPANIES]


def _get(url, headers=None, timeout=20, retries=2):
    last = None
    for _ in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=headers or UA_JSON)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(1.2)
    raise last


def _json(url, headers=None, timeout=20, retries=2):
    raw = _get(url, headers=headers, timeout=timeout, retries=retries)
    return json.loads(raw.decode("utf-8", "replace"))


def to_float(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).replace("$", "").replace(",", "").replace("%", "").replace("+", "").strip()
    if not s or s in ("-", "N/A", "n/a", "&nbsp;"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


# ---------------------------------------------------------------- 行情
def nasdaq_quote(sym):
    try:
        j = _json(f"https://api.nasdaq.com/api/quote/{sym}/info?assetclass=stocks")
        data = j.get("data") or {}
        for key in ("primaryData", "secondaryData"):
            d = data.get(key) or {}
            last = to_float(d.get("lastSalePrice"))
            if last is not None:
                return {"last": last, "chg": to_float(d.get("percentageChange")),
                        "source": "nasdaq"}
    except Exception:  # noqa: BLE001
        pass
    return None


def okx_quote(sym):
    try:
        import market  # noqa: PLC0415
        d = market.ticker(f"{sym}-USDT-SWAP")
        return {"last": d["last"], "chg": d["chg24h_pct"], "source": "okx"}
    except Exception:  # noqa: BLE001
        return None


def quotes():
    out = {}
    for sym in SYMBOLS:
        out[sym] = nasdaq_quote(sym) or okx_quote(sym)
    return out


def summary(sym):
    """52周区间 / 1年目标价 / 市值等（失败返回空 dict）"""
    try:
        j = _json(f"https://api.nasdaq.com/api/quote/{sym}/summary?assetclass=stocks")
        sd = (j.get("data") or {}).get("summaryData") or {}
        out = {}
        for k in ("FiftTwoWeekHighLow", "OneYrTarget", "MarketCap", "AnnualizedDividend"):
            v = sd.get(k)
            if isinstance(v, dict):
                v = v.get("value")
            if v:
                out[k] = v
        return out
    except Exception:  # noqa: BLE001
        return {}


# ---------------------------------------------------------------- 财报 / 除息
EARN_TIME = {
    "time-after-hours": (16, 0, "盘后"),
    "time-pre-market": (8, 0, "盘前"),
}


def fetch_earnings(start_date, days=9):
    """纳斯卡内幕财报日历：返回 [{symbol,date,time,eps,noests,lastyear,...}]"""
    out = []
    for i in range(days):
        d = start_date + timedelta(days=i)
        url = f"https://api.nasdaq.com/api/calendar/earnings?date={d.isoformat()}"
        try:
            j = _json(url)
        except Exception:  # noqa: BLE001
            continue
        rows = (j.get("data") or {}).get("rows") or []
        for r in rows:
            if r.get("symbol") not in SYMBOLS:
                continue
            out.append({
                "symbol": r.get("symbol"),
                "date": d,
                "time": r.get("time") or "",
                "eps": r.get("epsForecast") or "",
                "noests": r.get("noOfEsts") or "",
                "lastyear": r.get("lastYearEPS") or "",
                "quarter": r.get("fiscalQuarterEnding") or "",
                "name": r.get("name") or "",
            })
    return out


def fetch_dividends(start_date, days=9):
    out = []
    for i in range(days):
        d = start_date + timedelta(days=i)
        url = f"https://api.nasdaq.com/api/calendar/dividends?date={d.isoformat()}"
        try:
            j = _json(url)
        except Exception:  # noqa: BLE001
            continue
        cal = (j.get("data") or {}).get("calendar") or {}
        for r in cal.get("rows") or []:
            if r.get("symbol") not in SYMBOLS:
                continue
            out.append({
                "symbol": r.get("symbol"),
                "date": d,
                "ex_date": r.get("dividend_Ex_Date") or "",
                "rate": r.get("dividend_Rate"),
                "pay_date": r.get("payment_Date") or "",
            })
    return out


# ---------------------------------------------------------------- 宏观日历（Forex Factory）
def _ff_days(week_param):
    html = _get(f"https://www.forexfactory.com/calendar?week={week_param}",
                headers=UA_HTML, timeout=25).decode("utf-8", "replace")
    i = html.find("window.calendarComponentStates[1] =")
    if i < 0:
        raise RuntimeError("FF calendar state not found")
    seg = html[i:]
    j = seg.find("days:")
    if j < 0:
        raise RuntimeError("FF days key not found")
    start = seg.find("[", j)
    depth = 0
    instr = False
    esc = False
    end = None
    for k in range(start, len(seg)):
        ch = seg[k]
        if instr:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                instr = False
        else:
            if ch == '"':
                instr = True
            elif ch == "[":
                depth += 1
            elif ch == "]":
                depth -= 1
                if depth == 0:
                    end = k + 1
                    break
    if end is None:
        raise RuntimeError("FF days array not closed")
    return json.loads(seg[start:end])


def _sunday(d):
    return d - timedelta(days=(d.weekday() + 1) % 7)


def fetch_macro(now, days=7):
    """未来 N 天内美国高影响宏观事件（Forex Factory 高影响 USD）"""
    weeks = {}
    for d in (now, now + timedelta(days=days)):
        ws = _sunday(d.date())
        weeks[ws] = ws
    events = {}
    for ws in weeks:
        param = f"{ws.strftime('%b').lower()}{ws.day}.{ws.year}"
        for day in _ff_days(param):
            for e in day.get("events") or []:
                if e.get("currency") != "USD":
                    continue
                if (e.get("impactName") or "").lower() != "high":
                    continue
                ts = e.get("dateline")
                if not ts:
                    continue
                dt = datetime.fromtimestamp(ts, timezone.utc).astimezone(CST)
                if not (now <= dt <= now + timedelta(days=days)):
                    continue
                eid = e.get("id") or e.get("ebaseId") or (e.get("name"), ts)
                events[eid] = {
                    "name": (e.get("name") or "").strip(),
                    "dt": dt,
                    "forecast": (e.get("forecast") or "").strip(),
                    "previous": (e.get("previous") or "").strip(),
                    "actual": (e.get("actual") or "").strip(),
                }
    return sorted(events.values(), key=lambda x: x["dt"])


# ---------------------------------------------------------------- 翻译（可选，失败返回原文）
def translate_zh(text, timeout=12):
    try:
        q = urllib.parse.quote(text)
        url = ("https://translate.googleapis.com/translate_a/single?"
               "client=gtx&sl=en&tl=zh-CN&dt=t&q=" + q)
        raw = _get(url, headers=UA_HTML, timeout=timeout, retries=0)
        data = json.loads(raw.decode("utf-8", "replace"))
        parts = []
        for seg in data[0]:
            if seg and seg[0]:
                parts.append(seg[0])
        out = "".join(parts).strip()
        return out or text
    except Exception:  # noqa: BLE001
        return text

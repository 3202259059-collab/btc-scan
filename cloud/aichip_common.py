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


# ---------------------------------------------------------------- 宏观日历（TradingView 经济日历）
TV_HEADERS = {
    **UA_JSON,
    "Origin": "https://www.tradingview.com",
    "Referer": "https://www.tradingview.com/",
}
MACRO_TERMS = (
    "cpi", "inflation rate", "ppi", "pce", "non farm payrolls", "nonfarm payrolls",
    "unemployment rate", "average hourly earnings", "jolts", "fomc",
    "fed interest rate", "gdp", "retail sales", "ism", "consumer confidence",
    "michigan consumer sentiment",
)


def fetch_macro(now, days=7):
    """未来 N 天内美国高影响宏观事件（TradingView 经济日历，importance=1）"""
    start = (now.astimezone(timezone.utc) - timedelta(hours=2)).strftime(
        "%Y-%m-%dT%H:%M:%S.000Z")
    end = (now.astimezone(timezone.utc) + timedelta(days=days)).strftime(
        "%Y-%m-%dT%H:%M:%S.000Z")
    url = ("https://economic-calendar.tradingview.com/events?"
           + urllib.parse.urlencode({"from": start, "to": end, "countries": "US"}))
    j = _json(url, headers=TV_HEADERS, timeout=25)
    events = {}
    for e in j.get("result") or []:
        title = (e.get("title") or "").strip()
        low = title.lower()
        if not any(k in low for k in MACRO_TERMS):
            continue
        try:
            imp = int(e.get("importance"))
        except (TypeError, ValueError):
            imp = 0
        if imp < 1:
            continue
        ds = e.get("date")
        if not ds:
            continue
        try:
            dt = datetime.fromisoformat(ds.replace("Z", "+00:00")).astimezone(CST)
        except ValueError:
            continue
        if not (now <= dt <= now + timedelta(days=days)):
            continue
        eid = e.get("id") or (title, ds)
        events[eid] = {
            "name": title,
            "dt": dt,
            "forecast": e.get("forecast"),
            "previous": e.get("previous"),
            "unit": (e.get("unit") or "").strip(),
            "importance": imp,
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

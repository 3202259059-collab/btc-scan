#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""美股真正反转 · 严格确认提醒（云端，每日收盘后）

标的：QQQ, SPY（大盘）+ SOXX, NVDA（半导体/龙头确认）
严格确认条件（日线，需连续 2 个交易日全部满足）：
  - QQQ / SPY：收盘 > 50 日线 且 > 200 日线；RSI14 > 50；MACD DIF > DEA
  - SOXX / NVDA：收盘 > 50 日线；RSI14 > 50；MACD DIF > DEA
另加前提：QQQ 最近 60 个交易日内曾位于 200 日线下方（即从熊市/深度回调中反转，
不是上升趋势里的第一次条件达标）。

去重：一个下跌周期只推一次“确认”；QQQ 收盘重新跌破 200 日线后才会重新武装。
状态文件由 GitHub Actions cache 持久化。
"""
import json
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

STATE_PATH = os.environ.get("USREV_STATE", os.path.join(HERE, "us_reversal_state.json"))
DRY_RUN = os.environ.get("USREV_DRY_RUN", "").lower() in ("1", "true", "yes")
TITLE = "美股反转确认"
SYMBOLS = {
    "QQQ": {"asset": "etf", "need_200": True},
    "SPY": {"asset": "etf", "need_200": True},
    "SOXX": {"asset": "etf", "need_200": False},
    "NVDA": {"asset": "stocks", "need_200": False},
}


def _num(s):
    if s is None:
        return None
    text = str(s).replace("$", "").replace(",", "").replace("%", "").strip()
    if not text or text in ("N/A", "--", "n/a"):
        return None
    try:
        return float(text)
    except ValueError:
        return None


def fetch_history(sym, assetclass):
    start = (datetime.now(ac.CST).date() - timedelta(days=800)).isoformat()
    url = (f"https://api.nasdaq.com/api/quote/{sym}/historical?"
           f"assetclass={assetclass}&fromdate={start}&limit=600")
    j = ac._json(url)
    rows = ((j.get("data") or {}).get("tradesTable") or {}).get("rows") or []
    out = {}
    for r in rows:
        c = _num(r.get("close"))
        if c is None:
            continue
        try:
            d = datetime.strptime(r.get("date") or "", "%m/%d/%Y").date()
        except ValueError:
            continue
        out[d] = c
    return sorted(out.items())


def sma(vals, n):
    out = [None] * len(vals)
    s = 0.0
    for i, v in enumerate(vals):
        s += v
        if i >= n:
            s -= vals[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def ema(vals, n):
    if not vals:
        return []
    k = 2.0 / (n + 1)
    out = [vals[0]]
    for v in vals[1:]:
        out.append(v * k + out[-1] * (1 - k))
    return out


def rsi(vals, n=14):
    out = [None] * len(vals)
    if len(vals) <= n:
        return out
    gains = 0.0
    losses = 0.0
    for i in range(1, n + 1):
        d = vals[i] - vals[i - 1]
        if d > 0:
            gains += d
        else:
            losses -= d
    out[n] = 100.0 if losses == 0 else 100.0 - 100.0 / (1.0 + gains / losses)
    for i in range(n + 1, len(vals)):
        d = vals[i] - vals[i - 1]
        gain = d if d > 0 else 0.0
        loss = -d if d < 0 else 0.0
        gains = (gains * (n - 1) + gain) / n
        losses = (losses * (n - 1) + loss) / n
        out[i] = 100.0 if losses == 0 else 100.0 - 100.0 / (1.0 + gains / losses)
    return out


def macd(vals):
    e12 = ema(vals, 12)
    e26 = ema(vals, 26)
    dif = [a - b for a, b in zip(e12, e26)]
    dea = ema(dif, 9)
    return dif, dea


def compute_series(sym, assetclass):
    hist = fetch_history(sym, assetclass)
    dates = [d for d, _ in hist]
    closes = [c for _, c in hist]
    s50 = sma(closes, 50)
    s200 = sma(closes, 200)
    r = rsi(closes)
    dif, dea = macd(closes)
    by_date = {}
    for i, d in enumerate(dates):
        by_date[d] = {
            "close": closes[i],
            "sma50": s50[i],
            "sma200": s200[i],
            "rsi": r[i],
            "dif": dif[i],
            "dea": dea[i],
        }
    return by_date


def build_state(common, series):
    if not common:
        return {"processed": "", "armed": False, "last_signal": None}
    latest = common[-1]
    prev = common[-2] if len(common) > 1 else latest
    qqq = series["QQQ"]
    # 最近 60 个交易日里 QQQ 是否处于 200 日线下方（或当前就低于）
    window = common[max(0, len(common) - 61):-1] or common[-1:]
    armed = any(qqq[d]["close"] < qqq[d]["sma200"] for d in window if qqq[d]["sma200"] is not None)
    if qqq[latest]["sma200"] is not None and qqq[latest]["close"] < qqq[latest]["sma200"]:
        armed = True
    return {"processed": prev.isoformat(), "armed": armed, "last_signal": None}


def load_state(common, series):
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            st = json.load(f)
        if not isinstance(st, dict) or not st.get("processed"):
            raise ValueError
        st.setdefault("armed", False)
        st.setdefault("last_signal", None)
        return st
    except Exception:  # noqa: BLE001
        return build_state(common, series)


def main():
    now = datetime.now(ac.CST)
    try:
        series = {sym: compute_series(sym, cfg["asset"]) for sym, cfg in SYMBOLS.items()}
    except Exception as e:  # noqa: BLE001
        print("fetch history failed:", e, file=sys.stderr)
        return 1

    common = sorted(set.intersection(*(set(series[s]) for s in SYMBOLS)))
    if len(common) < 210:
        print(f"insufficient history: {len(common)} sessions", file=sys.stderr)
        return 1

    all_true = {}
    streak = {}
    prev_true = False
    run_len = 0
    for d in common:
        ok = True
        for sym, cfg in SYMBOLS.items():
            v = series[sym][d]
            if (v["sma50"] is None or v["rsi"] is None
                    or v["dif"] is None or v["dea"] is None):
                ok = False
                break
            if cfg["need_200"] and v["sma200"] is None:
                ok = False
                break
            if v["close"] <= v["sma50"]:
                ok = False
                break
            if cfg["need_200"] and v["close"] <= v["sma200"]:
                ok = False
                break
            if v["rsi"] <= 50 or v["dif"] <= v["dea"]:
                ok = False
                break
        all_true[d] = ok
        run_len = run_len + 1 if ok else 0
        streak[d] = run_len

    state = load_state(common, series)
    processed = datetime.strptime(state["processed"], "%Y-%m-%d").date()
    armed = bool(state.get("armed"))
    new_days = [d for d in common if d > processed]
    triggers = []
    qqq = series["QQQ"]
    prior_below_200 = {}
    for i, d in enumerate(common):
        prior_below_200[d] = any(
            qqq[common[j]]["sma200"] is not None
            and qqq[common[j]]["close"] < qqq[common[j]]["sma200"]
            for j in range(max(0, i - 60), i)
        )

    for d in new_days:
        qqq_v = qqq[d]
        # 新的下跌周期：QQQ 重新收在 200 日线下方，重新武装
        if qqq_v["sma200"] is not None and qqq_v["close"] < qqq_v["sma200"]:
            armed = True
        # 连续两天全部满足 = 确认发生（仅看该 streak 的第二天）
        if (armed and prior_below_200[d]
                and all_true[d] and streak[d] == 2):
            triggers.append(d)
            armed = False

    latest = common[-1]
    q = qqq[latest]
    print(f"[status] latest={latest:%Y-%m-%d} QQQ={q['close']:.2f} "
          f"sma50={q['sma50']:.2f} sma200={q['sma200']:.2f} "
          f"rsi={q['rsi']:.1f} all_true={all_true[latest]} "
          f"streak={streak[latest]} armed={armed} new_days={len(new_days)}")

    if not triggers:
        # 无信号也更新状态（processed / armed）
        if not DRY_RUN:
            state["processed"] = latest.isoformat()
            state["armed"] = armed
            with open(STATE_PATH, "w", encoding="utf-8") as f:
                json.dump(state, f, ensure_ascii=False)
        print("[no_signal]")
        return 0

    trigger = triggers[-1]
    lines = [f"【{TITLE}】{trigger:%Y-%m-%d}（美东收盘）"]
    for sym in ("QQQ", "SPY", "SOXX", "NVDA"):
        v = series[sym][trigger]
        if SYMBOLS[sym]["need_200"]:
            lines.append(
                f"{sym} {v['close']:.2f}｜50日 {v['sma50']:.2f} / 200日 {v['sma200']:.2f}"
                f"｜RSI {v['rsi']:.1f}｜MACD 多头"
            )
        else:
            lines.append(
                f"{sym} {v['close']:.2f}｜>50日 {v['sma50']:.2f}｜RSI {v['rsi']:.1f}｜MACD 多头"
            )
    lines.append("条件：四标的全部达标且连续2个交易日；QQQ此前处于200日线下方。")
    qv = qqq[trigger]
    lines.append(f"失效位：QQQ 收盘跌破 200 日线 {qv['sma200']:.2f} 即信号失效。")
    lines.append("风险：右侧确认仍可能回踩；只推每个下跌周期首次确认，不构成投资建议。")
    text = "\n".join(lines)
    print(text)
    print(f"[signal] trigger={trigger:%Y-%m-%d} triggers={[str(x) for x in triggers]}", file=sys.stderr)

    if DRY_RUN:
        print("[dry-run] skip push and state save", file=sys.stderr)
        return 0

    ok = False
    for attempt in range(3):
        results = notify.send(text, TITLE)
        if any(r[1] for r in results):
            ok = True
            print("[notify]", results, file=sys.stderr)
            break
        print(f"[notify] attempt {attempt + 1} failed: {results}", file=sys.stderr)
        time.sleep(2)
    if not ok:
        return 1

    state["processed"] = latest.isoformat()
    state["armed"] = armed
    state["last_signal"] = trigger.isoformat()
    with open(STATE_PATH, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AI 算力三巨头（NVDA/AVGO/MU）新闻提醒 · 云端每 2 小时

数据：OKX 永续/Nasdaq 实时价 + Google News RSS（中英文）
去重：状态文件记录已播报标题（GitHub Actions 用 cache 持久化）
推送：Bark（notify.send）
"""
import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import aichip_common as ac  # noqa: E402
import news as btcnews  # noqa: E402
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

STATE = os.environ.get("AICHIP_STATE", os.path.join(HERE, "aichip_news_state.json"))
DRY_RUN = os.environ.get("AICHIP_DRY_RUN", "").lower() in ("1", "true", "yes")
TITLE = "AI 算力三巨头新闻提醒"

HIGH_EN = [
    "earnings", "revenue", "profit", "guidance", "outlook", "forecast", "results",
    "quarter", "export control", "export controls", "export restriction", "export ban",
    "sanction", "investigation", "probe", "hearing", "lawsuit", "antitrust", "fine",
    "penalty", "rating", "price target", "upgrade", "downgrade", "acquisition",
    "merger", "buyback", "order", "backlog", "capacity", "hbm", "vera rubin",
    "blackwell", "asic", "xpu", "layoff", "recall", "halt", "suspend", "shipment",
    "license", "tariff", "split",
]
HIGH_ZH = [
    "财报", "业绩", "营收", "利润", "指引", "展望", "预警", "出口管制", "出口限制",
    "禁令", "断供", "制裁", "调查", "听证", "诉讼", "反垄断", "罚款", "监管",
    "审查", "评级", "目标价", "上调", "下调", "收购", "并购", "回购", "订单",
    "产能", "涨价", "降价", "裁员", "召回", "停产", "暂停", "恢复", "出货",
    "许可", "关税", "解禁", "拆分",
]
POS_EN = [
    "beat", "beats", "raise", "raises", "raised", "above", "upgrade", "record",
    "surge", "jump", "rally", "gain", "wins", "win", "approval", "approved",
    "strong", "boost", "higher", "outperform", "bullish", "approves",
]
NEG_EN = [
    "miss", "misses", "cut", "cuts", "cutting", "lower", "downgrade", "plunge",
    "slump", "drop", "falls", "fall", "decline", "probe", "investigation",
    "ban", "halt", "suspend", "lawsuit", "fine", "layoff", "recall", "warning",
    "warn", "weak", "loss", "tariff", "restriction", "bearish", "prohibits",
]
POS_ZH = [
    "超预期", "上调", "增长", "大涨", "上涨", "新高", "利好", "获批", "强劲",
    "订单", "突破", "反弹", "回升", "盈利", "创新高", "中标", "扩产",
]
NEG_ZH = [
    "不及预期", "下调", "下跌", "大跌", "暴跌", "新低", "利空", "禁令", "调查",
    "诉讼", "罚款", "裁员", "停产", "延期", "断供", "亏损", "警告", "下滑",
    "承压", "暂停", "减持", "跌停",
]
CJK = re.compile(r"[\u4e00-\u9fff]")


def _en_pattern(words):
    return re.compile(r"\b(?:" + "|".join(re.escape(w) for w in words) + r")\b", re.I)


_HIGH_EN_RE = _en_pattern(HIGH_EN)
_POS_EN_RE = _en_pattern(POS_EN)
_NEG_EN_RE = _en_pattern(NEG_EN)


def _load_state():
    try:
        with open(STATE, encoding="utf-8") as f:
            s = json.load(f)
        if not isinstance(s, dict):
            raise ValueError
    except Exception:  # noqa: BLE001
        s = {}
    s.setdefault("seen", {})
    s.setdefault("trans", {})
    s.setdefault("last_check", None)
    return s


def _save_state(s):
    tmp = STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False)
    os.replace(tmp, STATE)


def _key(title):
    return hashlib.md5(re.sub(r"\W+", "", title.lower()).encode("utf-8")).hexdigest()


def _relevant(code, title):
    t = title.lower()
    if code == "NVDA":
        return ("nvidia" in t or "nvda" in t or "英伟达" in title or "黄仁勋" in title)
    if code == "AVGO":
        if "博通集成" in title:
            return False
        return ("broadcom" in t or "avgo" in t or "博通" in title)
    if code == "MU":
        return ("micron" in t or "美光" in title)
    return False


def _impact(title):
    low = title.lower()
    pos = len(_POS_EN_RE.findall(low)) + sum(1 for w in POS_ZH if w in title)
    neg = len(_NEG_EN_RE.findall(low)) + sum(1 for w in NEG_ZH if w in title)
    if pos > neg:
        return "偏利好", "🟢"
    if neg > pos:
        return "偏利空", "🔴"
    return "中性观察", "🟡"


def _is_high(title):
    low = title.lower()
    if _HIGH_EN_RE.search(low):
        return True
    return any(w in title for w in HIGH_ZH)


def _translate(text, state):
    cache = state.setdefault("trans", {})
    if text in cache:
        return cache[text]
    out = ac.translate_zh(text)
    if out and out != text:
        cache[text] = out
        if len(cache) > 600:
            for k in list(cache)[:len(cache) - 600]:
                cache.pop(k, None)
    return out


def fetch_news(state):
    now = datetime.now(ac.CST)
    last = state.get("last_check")
    window = 3.0
    if last:
        try:
            last_dt = datetime.fromisoformat(last)
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=ac.CST)
            gap = (now - last_dt).total_seconds() / 3600
            window = min(24.0, max(3.0, gap + 0.5))
        except Exception:  # noqa: BLE001
            pass
    cutoff = now - timedelta(hours=window)
    items = []
    local_seen = set()
    errors = 0
    total = 0
    for c in ac.COMPANIES:
        for lang in ("en", "zh"):
            total += 1
            q = c[lang]
            try:
                rows = btcnews._rss(q, lang, limit=12)
            except Exception as e:  # noqa: BLE001
                errors += 1
                print(f"[rss] {q} {lang} fail: {str(e)[:100]}", file=sys.stderr)
                continue
            for r in rows:
                t = r.get("time")
                if not t or t < cutoff:
                    continue
                title = (r.get("title") or "").strip()
                if not title or not _relevant(c["symbol"], title):
                    continue
                key = _key(title)
                if key in state["seen"] or key in local_seen:
                    continue
                local_seen.add(key)
                items.append({
                    "symbol": c["symbol"], "title": title, "source": r.get("source") or "",
                    "time": t, "lang": lang, "key": key,
                })
            time.sleep(0.25)
    items.sort(key=lambda x: x["time"], reverse=True)
    return items, now, window, errors, total


def main():
    state = _load_state()
    try:
        items, now, window, errors, total = fetch_news(state)
    except Exception as e:  # noqa: BLE001
        print("fetch news failed:", e, file=sys.stderr)
        return 1

    high = []
    normal = []
    for it in items:
        if _is_high(it["title"]):
            high.append(it)
        else:
            normal.append(it)
    high = high[:5]
    normal = normal[:5]

    qs = ac.quotes()
    price_parts = []
    alerts = []
    for sym in ac.SYMBOLS:
        q = qs.get(sym)
        if q:
            chg = q.get("chg")
            chg_s = f"{chg:+.2f}%" if chg is not None else "n/a"
            price_parts.append(f"{sym} ${q['last']:.2f} ({chg_s})")
            if chg is not None and abs(chg) >= 4.0:
                alerts.append(f"{sym} {chg:+.2f}%")
        else:
            price_parts.append(f"{sym} 未取到")

    # 英文标题尽量翻译（仅限本次要展示的条目）
    for it in high + normal:
        if not CJK.search(it["title"]):
            it["title_cn"] = _translate(it["title"], state)
        else:
            it["title_cn"] = it["title"]

    lines = [f"【{TITLE}】{now:%m-%d %H:%M}（北京时间）"]
    if alerts:
        lines.append("⚠️ 股价异动：" + "｜".join(alerts))
    if high:
        lines.append("")
        lines.append("【高影响提醒】")
        for it in high:
            impact, emoji = _impact(it["title"])
            title = it["title_cn"][:110]
            lines.append(f"{emoji} {it['symbol']}｜{title}（{impact}）｜{it['source']}")
    if normal:
        lines.append("")
        lines.append("【三家公司动态】")
        for it in normal:
            impact, _ = _impact(it["title"])
            title = it["title_cn"][:110]
            lines.append(f"· {it['symbol']}｜{title}（{impact}）｜{it['source']}")
    if not high and not normal:
        lines.append("本时段无新增重大动态")
        if errors and errors >= total:
            lines.append("（新闻源本轮未取到，稍后会自动重试）")
    lines.append("")
    lines.append("最新价：" + "｜".join(price_parts))
    text = "\n".join(lines)

    print(text)
    print(f"[window] {window:.1f}h  high={len(high)} normal={len(normal)}", file=sys.stderr)

    if DRY_RUN:
        print("[dry-run] skip push and state save", file=sys.stderr)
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

    # 推送成功后才记录 seen / last_check，避免失败时丢新闻
    for it in high + normal:
        state["seen"][it["key"]] = it["time"].astimezone(ac.CST).isoformat()
    state["last_check"] = now.isoformat()
    keep = now - timedelta(days=7)
    for k, v in list(state["seen"].items()):
        try:
            if datetime.fromisoformat(v) < keep:
                state["seen"].pop(k, None)
        except Exception:  # noqa: BLE001
            state["seen"].pop(k, None)
    _save_state(state)
    print("[notify]", results, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Exceptional market moves from completed daily sessions; never live-price guesses."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timedelta, timezone
import json
import math
import re
from urllib.parse import quote
from zoneinfo import ZoneInfo

from .feeds import article_id
from .net import http


def market_article(source, instrument, payload, now):
    chart = payload.get("chart", {})
    if chart.get("error") or not chart.get("result"):
        raise ValueError("Market provider returned no chart")
    data = chart["result"][0]
    meta = data.get("meta", {})
    zone = ZoneInfo(meta.get("exchangeTimezoneName", "America/New_York"))
    indicators = data.get("indicators", {})
    closes = indicators.get("quote", [{}])[0].get("close", [])
    adjusted = indicators.get("adjclose", [{}])[0].get("adjclose", [])
    stamps = data.get("timestamp", [])
    if not stamps or not closes or not adjusted:
        raise ValueError("Market history is incomplete")
    sessions = []
    current_period = meta.get("currentTradingPeriod", {}).get("regular", {})
    current_start, current_end = current_period.get("start"), current_period.get("end")
    for index, stamp in enumerate(stamps):
        if index >= len(closes) or index >= len(adjusted):
            continue
        close, comparable = closes[index], adjusted[index]
        day = datetime.fromtimestamp(stamp, zone).date()
        # Current-session endpoints handle early closes when supplied by the provider.
        end = datetime.combine(day, time(16), zone).astimezone(timezone.utc)
        if current_start and current_end and datetime.fromtimestamp(current_start, zone).date() == day:
            end = datetime.fromtimestamp(current_end, timezone.utc)
        if end > now:
            continue
        sessions.append((end, close, comparable))
    sessions.sort(key=lambda session: session[0])
    # Yahoo may append a closed-session placeholder before publishing its prices.
    # Use the latest available dated session; never bridge an internal missing bar.
    while sessions and sessions[-1][1] is None and sessions[-1][2] is None:
        sessions.pop()
    if not sessions:
        raise ValueError("Market provider has no completed prices")
    if len(sessions) < 2:
        return None
    previous, latest = sorted(sessions)[-2:]
    if any(type(value) not in (int, float) or not math.isfinite(value) or value <= 0
           for row in (previous, latest) for value in row[1:]):
        raise ValueError("A completed market session has missing prices")
    if now - latest[0] > timedelta(days=4):
        return None
    change = (latest[2] / previous[2] - 1) * 100
    threshold = instrument["threshold_pct"]
    if not math.isfinite(threshold) or threshold <= 0:
        raise ValueError("Market threshold must be positive")
    if abs(change) < threshold:
        return None
    symbol = instrument["symbol"]
    url = f"https://finance.yahoo.com/quote/{quote(symbol, safe='')}/history/"
    day = latest[0].astimezone(zone).date().isoformat()
    title = f"{instrument['name']} ({symbol}): {change:+.2f}% за сессию {day}"
    text = (
        f"Latest available completed regular session: {day} ({zone.key}). {instrument['name']} ({symbol}). "
        f"Closing price: {latest[1]:.4f} {meta.get('currency', 'USD')}; "
        f"previous completed session close: {previous[1]:.4f}. "
        f"Change between provider-adjusted daily closes: {change:+.2f}%. "
        f"Configured unusual-move threshold: {threshold:.1f}%. Adjusted closes account for "
        "corporate actions; do not mistake a split for a crash. This is not an intraday quote. "
        "No cause, company news or investment recommendation is established by these prices."
    )
    return {"id": article_id(url, day), "url": url, "title": title, "source": source["name"],
            "source_id": source["id"], "group": source["group"],
            "published_at": latest[0].isoformat(), "discovered_at": now.isoformat(),
            "text": text, "text_kind": "feed", "market_signal": True,
            "market_benchmark": instrument.get("benchmark", False),
            "session_date": day, "symbol": symbol, "change_pct": round(change, 4)}


def collect_market(source, now):
    instruments = source.get("instruments", [])
    if not instruments or len(instruments) > 16:
        raise ValueError("Configure between 1 and 16 market instruments")
    for instrument in instruments:
        if not re.fullmatch(r"[A-Za-z0-9.^=-]{1,15}", instrument["symbol"]):
            raise ValueError("Invalid market symbol")
    def fetch(instrument):
        try:
            symbol = quote(instrument["symbol"], safe="")
            payload = json.loads(http(
                f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=1mo&interval=1d",
                timeout=12, retries=0, limit=400_000))
            return True, market_article(source, instrument, payload, now)
        except (RuntimeError, ValueError, KeyError, TypeError, IndexError):
            return False, None
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(fetch, instruments))
    if not any(ok for ok, _ in results):
        raise RuntimeError("All market instruments failed")
    # Quiet sessions deliberately return no candidates and still count as healthy.
    return [article for _, article in results if article is not None]

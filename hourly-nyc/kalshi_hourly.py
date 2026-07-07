"""Public Kalshi API access for the KXTEMPNYCH hourly series (read-only, no auth)."""
import requests

BASE = "https://api.elections.kalshi.com/trade-api/v2"
SERIES = "KXTEMPNYCH"


def open_markets(timeout=15):
    """All open KXTEMPNYCH markets, grouped by event ticker."""
    r = requests.get(f"{BASE}/markets", params={
        "series_ticker": SERIES, "status": "open", "limit": 200}, timeout=timeout)
    r.raise_for_status()
    events = {}
    for m in r.json().get("markets", []):
        events.setdefault(m["event_ticker"], []).append({
            "ticker": m["ticker"],
            "floor_strike": m.get("floor_strike"),
            "sub_title": m.get("yes_sub_title", ""),
            "yes_bid": _cents(m, "yes_bid_dollars"),
            "yes_ask": _cents(m, "yes_ask_dollars"),
            "no_bid": _cents(m, "no_bid_dollars"),
            "no_ask": _cents(m, "no_ask_dollars"),
            "close_time": m.get("close_time"),
            "volume": m.get("volume_fp") or m.get("volume"),
        })
    for mkts in events.values():
        mkts.sort(key=lambda x: x["floor_strike"] or 0)
    return events


def _cents(m, key):
    v = m.get(key)
    try:
        return round(float(v) * 100)
    except (TypeError, ValueError):
        return None


def next_event(timeout=15):
    """(event_ticker, close_time_iso, markets) for the soonest-closing open event, or None."""
    events = open_markets(timeout=timeout)
    if not events:
        return None
    et = min(events, key=lambda e: min(m["close_time"] or "9999" for m in events[e]))
    close = min(m["close_time"] for m in events[et] if m["close_time"])
    return et, close, events[et]


if __name__ == "__main__":
    ne = next_event()
    if not ne:
        print("no open KXTEMPNYCH events")
    else:
        et, close, mkts = ne
        print(et, "closes", close)
        for m in mkts:
            print(f"  {m['sub_title']:>14}  yes {m['yes_bid']}/{m['yes_ask']}  vol {m['volume']}")

#!/usr/bin/env python3
"""Fetch NWS Daily Climate Reports as a public proxy for TWC daily highs.

Kalshi's current rules name The Weather Company, whose public page says its US
daily climate reports relay NWS/NOAA CLI values with CF6 fallback.  A CLI is a
close source-matched comparator, but it is not Kalshi's authoritative result.
"""
import datetime
import json
import re
import urllib.request

API = "https://api.weather.gov"
USER_AGENT = "weather-revisit/1.0 (weather dashboard)"


def parse_product(product, climate_id):
    """Parse one CLI product; return None if station/date/high cannot be verified."""
    body = product.get("productText") or ""
    if not re.search(rf"(?m)^\s*{re.escape(climate_id)}\s*$", body):
        return None
    match = re.search(r"CLIMATE SUMMARY FOR\s+([A-Z]+)\s+(\d{1,2})\s+(\d{4})", body)
    if not match:
        return None
    try:
        date = datetime.datetime.strptime(" ".join(match.groups()), "%B %d %Y").date()
    except ValueError:
        return None
    section = body.split("TEMPERATURE (F)", 1)
    if len(section) < 2:
        return None
    section = section[1].split("PRECIPITATION", 1)[0]
    high = re.search(r"(?m)^\s*MAXIMUM\s+(-?\d+)\b", section)
    if not high:
        return None
    coverage = "full_day" if re.search(r"\bYESTERDAY\b", section) else "partial"
    return {
        "date": date.isoformat(), "climate_id": climate_id,
        "high_f": int(high.group(1)), "coverage": coverage,
        "issued_at": product.get("issuanceTime"),
        "url": API + "/products/" + str(product.get("id", "")),
    }


def _get_json(url, timeout):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                              "Accept": "application/geo+json"})
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return json.load(response)


def fetch_recent(climate_id, timeout=12, max_products=6):
    """Return newest parsed report per date for a Kalshi CLI location code."""
    if not re.fullmatch(r"CLI[A-Z0-9]{3,4}", climate_id):
        raise ValueError("invalid CLI location code")
    location = climate_id[3:]
    listing = _get_json(f"{API}/products/types/CLI/locations/{location}", timeout)
    out = {}
    for item in (listing.get("@graph") or [])[:max_products]:
        product_id = item.get("id")
        if not product_id:
            continue
        product = _get_json(f"{API}/products/{product_id}", timeout)
        report = parse_product(product, climate_id)
        if report:
            current = out.get(report["date"])
            if current is None or (report["issued_at"] or "") > (current["issued_at"] or ""):
                out[report["date"]] = report
    return out

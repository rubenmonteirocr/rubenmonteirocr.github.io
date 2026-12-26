#!/usr/bin/env python3
"""Hourly self-refresh for PARAISO DOS COMPONENTES public data.

GitHub Actions cannot reach the private Muse space, so this script
re-checks offer pages directly. It only updates an offer when a price is
parsed with confidence from structured data (JSON-LD / meta tags) and
passes a sanity check against the previous price. Blocked or unparsable
pages keep their last verified values and old checkedAt: never invented.
Unknown shipping stays null ("por confirmar"), never zero.
"""
import json
import re
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

OVERRIDES = Path("paraiso-dos-componentes/assets/overrides.js")
BATCH = 200  # oldest offers per run; full catalogue rotates in ~5 hours
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def parse_price(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace("\xa0", "").replace("€", "")
    text = text.replace(" ", "")
    if "," in text and "." in text:
        text = text.replace(".", "").replace(",", ".")
    elif "," in text:
        text = text.replace(",", ".")
    try:
        return float(text)
    except ValueError:
        return None


def walk(node, found):
    if isinstance(node, dict):
        offers = node.get("offers")
        if isinstance(offers, dict):
            offers = [offers]
        if isinstance(offers, list):
            for offer in offers:
                if isinstance(offer, dict) and "price" in offer:
                    found.append(offer)
        for value in node.values():
            walk(value, found)
    elif isinstance(node, list):
        for item in node:
            walk(item, found)


def extract(html):
    """Return (price, stock, shipping) or (None, None, None)."""
    found = []
    for block in re.findall(r'application/ld\+json[^>]*>(.*?)</script>', html, re.S):
        try:
            walk(json.loads(block.strip()), found)
        except (ValueError, TypeError):
            continue
    for offer in found:
        price = parse_price(offer.get("price"))
        if not price or price <= 0:
            continue
        availability = str(offer.get("availability", ""))
        stock = None
        if "InStock" in availability or "PreOrder" in availability:
            stock = "in"
        elif "OutOfStock" in availability or "SoldOut" in availability:
            stock = "out"
        shipping = None
        details = offer.get("shippingDetails")
        if isinstance(details, dict):
            rate = details.get("shippingRate")
            if isinstance(rate, dict):
                shipping = parse_price(rate.get("value"))
        return price, stock, shipping
    meta = re.search(
        r'(?:product:price:amount|og:price:amount)"\s+content="([^"]+)"', html)
    if meta:
        price = parse_price(meta.group(1))
        if price and price > 0:
            return price, None, None
    return None, None, None


def check(offer):
    url, old_price, old_shipping, old_stock, _checked = offer
    if "amazon." in url:
        return offer, False
    try:
        request = urllib.request.Request(url, headers={
            "User-Agent": UA,
            "Accept-Language": "pt-PT,pt;q=0.9,en;q=0.5",
        })
        with urllib.request.urlopen(request, timeout=20) as response:
            html = response.read(3_000_000).decode("utf-8", "ignore")
    except Exception:
        return offer, False
    price, stock, shipping = extract(html)
    if price is None:
        return offer, False
    # Sanity: reject absurd jumps (wrong product, instalment price, etc.)
    if old_price and not (old_price * 0.25 <= price <= old_price * 4):
        return offer, False
    updated = [
        url,
        round(price, 2),
        round(shipping, 2) if shipping is not None else old_shipping,
        stock if stock is not None else old_stock,
        now_iso(),
    ]
    return updated, True


def main():
    raw = OVERRIDES.read_text(encoding="utf-8")
    data = json.loads(raw.split("=", 1)[1].strip().rstrip(";"))
    offers = data["offers"]
    # Rotate the window every hour instead of always taking the oldest:
    # blocked offers keep their old checkedAt, so "200 oldest" retries the
    # same blocked batch forever and never reaches the rest of the catalogue.
    # A rotating window covers every offer roughly every len/BATCH hours,
    # while checkedAt stays honest (only bumped on a confirmed price).
    epoch_hour = int(datetime.now(timezone.utc).timestamp() // 3600)
    start = (epoch_hour * BATCH) % len(offers) if offers else 0
    batch_idx = [(start + offset) % len(offers)
                 for offset in range(min(BATCH, len(offers)))]
    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(check, [offers[i] for i in batch_idx]))
    updated = 0
    for idx, (offer, ok) in zip(batch_idx, results):
        if ok:
            offers[idx] = offer
            updated += 1
    if updated:
        # Only move publishedAt when prices actually changed; a fresh
        # timestamp over unchanged data would claim a refresh that did not happen.
        data["publishedAt"] = now_iso()
        OVERRIDES.write_text(
            "window.__PARAISO_OVERRIDES__=" + json.dumps(data, ensure_ascii=False) + ";\n",
            encoding="utf-8")
    print(f"checked={len(batch_idx)} updated={updated} "
          f"blocked_or_unparsed={len(batch_idx) - updated} "
          f"publishedAt={data['publishedAt']} total={len(offers)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

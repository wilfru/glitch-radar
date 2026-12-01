#!/usr/bin/env python3
"""Glitch Radar - scans for Amazon.ca price errors and big drops.

Sources (each one optional):
  1. RSS feeds from deal communities (RedFlagDeals, r/PriceErrors), filtered
     for Amazon posts that mention a price error or a huge discount.
  2. Keepa "deals" API: products whose price just fell far below their
     30-day average on Amazon.ca. Needs KEEPA_KEY (paid Keepa API plan).
  3. Your watchlist (config.json): specific ASINs, alert under a target price
     or on a big drop vs. the 90-day average. Also uses Keepa.

New finds are pushed to your phone through ntfy (NTFY_TOPIC) and written
to docs/deals.json, which the installable web app reads.

Standard library only - no pip install needed.
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "scanner" / "config.json"
SEEN = ROOT / "data" / "seen.json"
OUT = ROOT / "docs" / "deals.json"
UA = "Mozilla/5.0 (GlitchRadar personal deal alerts)"
KEEPA = "https://api.keepa.com"
AMAZON_HOSTS = {1: "amazon.com", 2: "amazon.co.uk", 3: "amazon.de", 4: "amazon.fr",
                6: "amazon.ca", 8: "amazon.it", 9: "amazon.es", 11: "amazon.com.mx"}

PCT_RE = re.compile(r"(?:-\s?(\d{2,3})(?:\.\d+)?\s?%|down\s+(\d{2,3})(?:\.\d+)?\s?%|(\d{2,3})(?:\.\d+)?\s?%\s*(?:off|drop|down|price drop|less|cheaper|rabais))", re.I)
UPTO_RE = re.compile(r"(?:up to|jusqu'?[àa])\s*-?\d{2,3}\s?%(?:\s*off)?", re.I)  # sale roundups, not one item
WAS_RE = re.compile(r"\$\s?(\d+(?:[.,]\d{1,2})?)[^$]{0,25}?(?:was|reg\.?|list|retail|orig)[^$]{0,6}\$\s?(\d+(?:[.,]\d{1,2})?)", re.I)
FEEDS = ROOT / "data" / "feeds.json"
PRICE_RE = re.compile(r"\$\s?(\d+(?:[.,]\d{1,2})?)")


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def http_get(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "identity"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def load_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(path, data):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- RSS -----
def parse_feed(xml_bytes):
    """Return [(title, link, published)] for RSS 2.0 or Atom."""
    root = ET.fromstring(xml_bytes)
    items = []
    for it in root.iter():
        tag = it.tag.split("}")[-1]
        if tag not in ("item", "entry"):
            continue
        title = link = pub = ""
        for ch in it:
            t = ch.tag.split("}")[-1]
            if t == "title":
                title = (ch.text or "").strip()
            elif t == "link":
                link = ch.get("href") or (ch.text or "").strip()
            elif t in ("pubDate", "published", "updated") and not pub:
                pub = (ch.text or "").strip()
        if title and link:
            items.append((title, link, pub))
    return items


def classify_post(title, cfg):
    """Return (kind, drop_pct) or None if the post is not interesting."""
    text = UPTO_RE.sub(" ", title)
    low = text.lower()
    glitch = any(k in low for k in cfg["glitch_keywords"])
    m = PCT_RE.search(text)
    pct = int(next(g for g in m.groups() if g)) if m else None
    if pct is None:  # "$19.99 (was $199.99)"
        w = WAS_RE.search(text)
        if w:
            now_p, was_p = (float(x.replace(",", ".")) for x in w.groups())
            if was_p > now_p > 0:
                pct = round((1 - now_p / was_p) * 100)
    if pct is not None and pct >= cfg["glitch_drop_percent"]:
        glitch = True
    if glitch:
        return "glitch", pct
    if pct and pct >= cfg["min_drop_percent"]:
        return "drop", pct
    return None


def scan_feeds(cfg, log, status):
    finds = []
    for feed in cfg["rss_feeds"]:
        if not feed.get("enabled", True):
            continue
        st = status.setdefault(feed["name"], {})
        try:
            items = parse_feed(http_get(feed["url"]))
        except Exception as e:  # one bad feed must not stop the run
            log(f"feed {feed['name']}: {e}")
            st.update(last_error=str(e)[:200], last_error_at=now_iso())
            continue
        new_feed = not st.get("ok_at")
        st.update(ok_at=now_iso(), items=len(items), last_error=None,
                  sample=[t for t, _, _ in items[:3]])  # helps tune filters
        for title, link, pub in items:
            low = title.lower()
            if not all(r in low for r in feed.get("require", [])):
                continue
            hit = classify_post(title, cfg)
            if not hit and feed.get("force_kind"):  # feeds that only list errors
                hit = (feed["force_kind"], None)
            if not hit:
                continue
            kind, pct = hit
            pm = PRICE_RE.search(title)
            finds.append({
                "silent": new_feed,  # first fetch of a newly added feed: record, don't alert
                "id": "rss:" + link,
                "kind": kind,
                "source": feed["name"],
                "title": title,
                "url": link,
                "price": float(pm.group(1).replace(",", ".")) if pm else None,
                "avg": None,
                "drop": pct,
                "posted": pub,
            })
        log(f"feed {feed['name']}: {len(items)} items checked")
    return finds


# -------------------------------------------------------------- Keepa -----
def keepa_price(cents):
    return round(cents / 100, 2) if isinstance(cents, (int, float)) and cents > 0 else None


def pick(arr, i):
    try:
        return arr[i]
    except (IndexError, TypeError):
        return None


def scan_keepa_deals(cfg, key, log):
    """Products whose current price dropped >= min_drop vs. their 30-day average."""
    dom = cfg["keepa_domain"]
    finds = []
    for pt in cfg["keepa_price_types"]:  # 0 = sold by Amazon, 1 = new 3rd-party
        sel = {
            "page": 0, "domainId": dom, "priceTypes": [pt],
            "dateRange": 2,  # 0 day, 1 week, 2 month, 3 three months
            "deltaPercentRange": [cfg["min_drop_percent"], 100],
            "currentRange": [cfg.get("min_price_cents", 500), 10_000_000],
            "isRangeEnabled": True, "isFilterEnabled": False,
            "sortType": 4,  # sort by percentage delta
        }
        url = f"{KEEPA}/deal?key={urllib.parse.quote(key)}&selection={urllib.parse.quote(json.dumps(sel))}"
        try:
            data = json.loads(http_get(url, timeout=40))
        except Exception as e:
            log(f"keepa deals (type {pt}): {e}")
            continue
        rows = (data.get("deals") or {}).get("dr") or []
        for d in rows:
            asin = d.get("asin")
            cur = keepa_price(pick(d.get("current"), pt))
            avg = keepa_price(pick(pick(d.get("avg"), 2), pt))
            if not asin or not cur or not avg or cur >= avg:
                continue
            drop = round((1 - cur / avg) * 100)
            if drop < cfg["min_drop_percent"]:
                continue
            finds.append(product_find(asin, d.get("title"), cur, avg, drop, dom,
                                      cfg, "Keepa" + (" (Amazon)" if pt == 0 else " (3rd-party)")))
        log(f"keepa deals type {pt}: {len(rows)} rows, tokens left {data.get('tokensLeft')}")
    return finds


def scan_watchlist(cfg, key, log):
    wl = [w for w in cfg.get("watchlist", []) if w.get("asin") and not w["asin"].startswith("B0EXAMPLE")]
    if not wl:
        return []
    dom = cfg["keepa_domain"]
    by_asin = {w["asin"]: w for w in wl}
    finds = []
    for i in range(0, len(wl), 20):
        chunk = ",".join(w["asin"] for w in wl[i:i + 20])
        url = f"{KEEPA}/product?key={urllib.parse.quote(key)}&domain={dom}&asin={chunk}&stats=90"
        try:
            data = json.loads(http_get(url, timeout=40))
        except Exception as e:
            log(f"keepa watchlist: {e}")
            continue
        for p in data.get("products") or []:
            st = p.get("stats") or {}
            prices = [keepa_price(pick(st.get("current"), t)) for t in (0, 1)]
            prices = [x for x in prices if x]
            if not prices:
                continue
            cur = min(prices)
            avgs = [keepa_price(pick(st.get("avg90"), t)) for t in (0, 1)]
            avgs = [x for x in avgs if x]
            avg = min(avgs) if avgs else None
            drop = round((1 - cur / avg) * 100) if avg and cur < avg else 0
            w = by_asin.get(p.get("asin"), {})
            target = w.get("target")
            if (target and cur <= target) or drop >= cfg["min_drop_percent"]:
                f = product_find(p["asin"], p.get("title") or w.get("note"), cur, avg, drop, dom, cfg, "Watchlist")
                f["kind"] = "watch" if drop < cfg["glitch_drop_percent"] else "glitch"
                finds.append(f)
        log(f"keepa watchlist: checked {len(data.get('products') or [])} products")
    return finds


def product_find(asin, title, cur, avg, drop, dom, cfg, source):
    host = AMAZON_HOSTS.get(dom, "amazon.ca")
    return {
        # include price so a further drop on the same item alerts again
        "id": f"asin:{asin}:{cur}",
        "kind": "glitch" if drop >= cfg["glitch_drop_percent"] else "drop",
        "source": source,
        "title": (title or asin)[:200],
        "url": f"https://www.{host}/dp/{asin}",
        "asin": asin,
        "price": cur,
        "avg": avg,
        "drop": drop,
        "posted": "",
    }


# --------------------------------------------------------------- ntfy -----
def push(find, topic, server, log):
    drop = f"-{find['drop']}% " if find.get("drop") else ""
    price = f"${find['price']:.2f}" if find.get("price") else ""
    avg = f" (avg ${find['avg']:.2f})" if find.get("avg") else ""
    label = {"glitch": "POSSIBLE PRICE ERROR", "watch": "Watchlist hit", "drop": "Big drop"}[find["kind"]]
    body = {
        "topic": topic,
        "title": f"{label} {drop}{price}".strip(),
        "message": f"{find['title']}\n{price}{avg} - via {find['source']}",
        "click": find["url"],
        "tags": ["rotating_light"] if find["kind"] == "glitch" else ["moneybag"],
        "priority": 5 if find["kind"] == "glitch" else 4,
    }
    req = urllib.request.Request(server.rstrip("/"), data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "User-Agent": UA})
    tok = os.environ.get("NTFY_TOKEN")
    if tok:
        req.add_header("Authorization", "Bearer " + tok)
    try:
        urllib.request.urlopen(req, timeout=15).read()
    except Exception as e:
        log(f"ntfy push failed: {e}")


# --------------------------------------------------------------- main -----
def run(dry_run=False, log=print):
    cfg = load_json(CONFIG, None)
    if cfg is None:
        sys.exit(f"missing {CONFIG}")
    key = os.environ.get("KEEPA_KEY", "").strip()
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    server = os.environ.get("NTFY_SERVER", "https://ntfy.sh").strip()

    status = load_json(FEEDS, {})
    finds = scan_feeds(cfg, log, status)
    if key:
        finds += scan_keepa_deals(cfg, key, log)
        finds += scan_watchlist(cfg, key, log)
    else:
        log("KEEPA_KEY not set - Keepa scan and watchlist skipped (RSS only)")

    # same product found by several scans: keep the strongest signal
    best = {}
    for f in finds:
        k = f.get("asin") or f["id"]
        if k not in best or (f["kind"] == "glitch", f.get("drop") or 0) > (best[k]["kind"] == "glitch", best[k].get("drop") or 0):
            best[k] = f
    finds = list(best.values())

    seen = load_json(SEEN, {})
    cutoff = time.time() - cfg.get("forget_after_days", 14) * 86400
    seen = {k: v for k, v in seen.items() if v > cutoff}
    first_run = not SEEN.exists()

    new = [f for f in finds if f["id"] not in seen]
    # glitches first, then biggest drop
    new.sort(key=lambda f: (f["kind"] != "glitch", -(f.get("drop") or 0)))
    stamp = now_iso()
    for f in new:
        seen[f["id"]] = time.time()
        f["found"] = stamp

    max_push = cfg.get("max_pushes_per_run", 8)
    loud = [f for f in new if not f.pop("silent", False)]
    if first_run:
        log(f"first run: recording {len(new)} existing posts without alerting")
    elif topic and not dry_run:
        for f in loud[:max_push]:
            push(f, topic, server, log)
    if len(loud) < len(new):
        log(f"{len(new) - len(loud)} posts from newly added feeds recorded without alerting")
    for f in new:
        pct = f"-{f['drop']}% " if f.get("drop") else ""
        log(f"NEW [{f['kind']}] {pct}{f['title'][:90]}")

    if not dry_run:
        board = load_json(OUT, {"deals": []})
        deals = (new + board.get("deals", []))[: cfg.get("keep_on_dashboard", 200)]
        save_json(OUT, {"updated": stamp, "sources": source_status(cfg, key), "deals": deals})
        save_json(SEEN, seen)
        save_json(FEEDS, status)
    log(f"done: {len(finds)} matches, {len(new)} new")
    return new


def source_status(cfg, key):
    s = [f["name"] for f in cfg["rss_feeds"] if f.get("enabled", True)]
    if key:
        s.append("Keepa")
    return s


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="print finds, no push, no file writes")
    run(ap.parse_args().dry_run)

#!/usr/bin/env python3
"""House4Sale — find homes for sale on homes.co.nz that match your criteria.

Usage:
    python3 app.py            # start the web app at http://localhost:8765
    python3 app.py check      # run all saved searches, report + notify new listings

Standard library only; no installs required.
"""

import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

GATEWAY = "https://gateway.homes.co.nz"
SITE = "https://homes.co.nz"
IMAGE_RESIZE = "https://images.homes.co.nz/resize/fit/600/400/ce/0/plain/"
PAGE_SIZE = 300
MAX_PAGES = 10  # up to 3,000 newest listings per search
PORT = int(os.environ.get("PORT", 8765))
HOST = os.environ.get("HOST", "127.0.0.1")  # set HOST=0.0.0.0 to reach it from other devices

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("DATA_DIR") or os.path.join(ROOT, "data")
STATIC_DIR = os.path.join(ROOT, "static")
SEARCHES_FILE = os.path.join(DATA_DIR, "searches.json")
SEEN_FILE = os.path.join(DATA_DIR, "seen.json")
ALERTED_FILE = os.path.join(DATA_DIR, "alerted.json")  # {listing id: when}; never alert twice
ALERTS_FILE = os.path.join(DATA_DIR, "alerts.json")  # homes you were alerted about, newest first
SHORTLIST_FILE = os.path.join(DATA_DIR, "shortlist.json")  # legacy; migrated into ratings
RATINGS_FILE = os.path.join(DATA_DIR, "ratings.json")
RATINGS = ("not", "potential", "good", "excellent")
SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0 Safari/537.36",
    "Origin": SITE,
    "Referer": SITE + "/",
    "Accept": "application/json",
}

_lock = threading.Lock()
_cache = {}  # request key -> (expires_at, data)
CACHE_TTL = 300


# ---------------------------------------------------------------- storage

def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(path, data):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)


# ---------------------------------------------------------------- homes.co.nz gateway

def encode_polyline(points):
    """Google encoded-polyline for a list of (lat, lng)."""
    out, prev_lat, prev_lng = [], 0, 0
    for lat, lng in points:
        lat_i, lng_i = round(lat * 1e5), round(lng * 1e5)
        for delta in (lat_i - prev_lat, lng_i - prev_lng):
            v = ~(delta << 1) if delta < 0 else delta << 1
            while v >= 0x20:
                out.append(chr((0x20 | (v & 0x1F)) + 63))
                v >>= 5
            out.append(chr(v + 63))
        prev_lat, prev_lng = lat_i, lng_i
    return "".join(out)


def gateway(path, body=None, params=None):
    url = GATEWAY + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    data = None
    headers = dict(HEADERS)
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def typeahead(q):
    res = gateway("/typeahead/search", params={"Address": q}).get("Results") or []
    return [
        {"title": r["Title"], "lat": r["Lat"], "lng": r["Long"], "type": r["Type"],
         "suburb_id": r.get("SuburbID"), "city_id": r.get("CityID"), "size": r.get("Size") or 0,
         "property_id": r.get("PropertyID")}
        for r in res
        if r.get("Lat") is not None
    ]


def lookup_address(lat, lng, property_id=None, title=""):
    """Look up one property (for sale or not) by its typeahead point."""
    d = 0.0006
    poly = encode_polyline([(lat + d, lng - d), (lat - d, lng - d), (lat - d, lng + d), (lat + d, lng + d), (lat + d, lng - d)])
    cards = gateway("/map/cards", body={"polylines": [poly], "limit": 100, "page": 1, "for_sale": False}).get("cards") or []
    if not cards:
        return None
    want = (title.split(",")[0] or "").strip().lower()
    def score(c):
        pd = c.get("property_details") or {}
        addr = (pd.get("display_address") or pd.get("address") or "").split(",")[0].strip().lower()
        p = c.get("point") or {}
        dist = ((p.get("lat", 0) - lat) ** 2 + (p.get("long", 0) - lng) ** 2) ** 0.5
        return (0 if property_id and c.get("property_id") == property_id else 1,
                0 if want and addr == want else 1, dist)
    card = min(cards, key=score)
    l = normalize(card)
    state, when = card.get("state"), card.get("date")
    l["status"] = {0: "for_sale", 1: "sold", 3: "rent"}.get(state, "off_market")
    if state == 0:
        l["sold_reason"] = sold_reason(l)
        l["status_text"] = "For sale"
    elif state == 1:
        sold_on = datetime.fromisoformat(when.replace("Z", "+00:00")).strftime(" %b %Y") if when else ""
        l["status_text"] = "Sold" + sold_on + (f" for {l['display_price']}" if l["display_price"] else "")
    elif state == 3:
        l["status_text"] = "For rent" + (f" · {l['display_price']}" if l["display_price"] else "")
    else:
        l["status_text"] = "Not currently for sale"
        l["display_price"] = ""
    l["status_date"] = when
    if state != 0:
        l["listed"] = None
    l["exact"] = score(card)[:2] != (1, 1)
    return l


def _num(v):
    try:
        return float(v) if v not in (None, "", 0) else None
    except (TypeError, ValueError):
        return None


def normalize(card):
    pd = card.get("property_details") or {}
    agent = card.get("agent") or {}
    branches = card.get("branches") or []
    img = pd.get("cover_image_url") or ""
    beds = pd.get("num_bedrooms") or _num(pd.get("latest_bedrooms"))
    baths = pd.get("num_bathrooms") or _num(pd.get("latest_bathrooms"))
    return {
        "id": card.get("listing_id") or card.get("id"),
        "url": SITE + "/address" + card["url"] if card.get("url") else None,
        "address": pd.get("display_address") or pd.get("address"),
        "suburb": (pd.get("suburb") or "").title(),
        "city": (pd.get("city") or "").title(),
        "suburb_id": pd.get("suburb_id"),
        "city_id": pd.get("city_id"),
        "lat": (card.get("point") or {}).get("lat"),
        "lng": (card.get("point") or {}).get("long"),
        "beds": int(beds) if beds else None,
        "baths": int(baths) if baths else None,
        "cars": pd.get("num_car_spaces") or None,
        "land_area": _num(pd.get("land_area")),
        "floor_area": _num(pd.get("floor_area")),
        "price": card.get("price"),
        "display_price": card.get("display_price") or "",
        "estimate": pd.get("display_estimated_value_short") or "",
        "estimate_low": pd.get("display_estimated_lower_value_short") or "",
        "estimate_high": pd.get("display_estimated_upper_value_short") or "",
        "capital_value": pd.get("capital_value") or None,
        "cv_short": pd.get("display_capital_value_short") or "",
        "headline": pd.get("headline") or "",
        "image": IMAGE_RESIZE + img if img else pd.get("google_street_view_url"),
        "listed": card.get("date"),
        "ownership": pd.get("ownership_type") or "",
        "decade_built": pd.get("decade_built"),
        "agent": agent.get("name") or "",
        "agency": " ".join(
            x for x in ((branches[0].get("brand_name"), branches[0].get("branch_name")) if branches else ()) if x
        ),
    }


def fetch_listings(bounds, f):
    """Fetch for-sale listings inside bounds, server-side filters applied."""
    n, s, e, w = bounds["n"], bounds["s"], bounds["e"], bounds["w"]
    poly = encode_polyline([(n, w), (s, w), (s, e), (n, e), (n, w)])
    body = {"polylines": [poly], "limit": PAGE_SIZE, "for_sale": True}
    if f.get("beds_min"):
        body["num_bedrooms"] = int(f["beds_min"])
    if f.get("baths_min"):
        body["num_bathrooms"] = int(f["baths_min"])
    if f.get("price_min"):
        body["sale_min"] = int(f["price_min"])
    if f.get("price_max"):
        body["sale_max"] = int(f["price_max"])

    max_age = _num(f.get("listed_within_days"))
    key = json.dumps(body, sort_keys=True) + str(max_age)
    with _lock:
        hit = _cache.get(key)
        if hit and hit[0] > time.time():
            return hit[1]

    # Results come back newest-first, so a "listed within" filter lets us stop paging early.
    cards, total, reached_cutoff = [], 0, False
    for page in range(1, MAX_PAGES + 1):
        d = gateway("/map/cards", body={**body, "page": page})
        batch = d.get("cards") or []
        total = d.get("hits") or total
        cards.extend(batch)
        if max_age and batch and (days_since(batch[-1].get("date")) or 0) > max_age:
            reached_cutoff = True
            break
        if len(batch) < PAGE_SIZE or len(cards) >= total:
            break
        time.sleep(0.3)  # be polite

    listings, ids = [], set()
    for c in cards:
        if c.get("state") != 0:  # 0 = for sale
            continue
        item = normalize(c)
        if item["id"] in ids:
            continue
        ids.add(item["id"])
        listings.append(item)
    result = {"listings": listings, "total": total,
              "truncated": total > len(cards) and not reached_cutoff}
    with _lock:
        _cache[key] = (time.time() + CACHE_TTL, result)
    return result


def days_since(iso):
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (datetime.now(timezone.utc) - dt).total_seconds() / 86400


MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
SALE_DATE_RE = re.compile(r"(auction|deadline|tender)\D*?(\d{1,2})\s+([a-z]{3})", re.I)
SOLD_RE = re.compile(
    r"\b(sold|under contract|under offer|sale pending|unconditional|pre-?auction (offer )?accepted"
    r"|offer accepted)\b", re.I)
# "Must be sold", "Owners need sold", "2 of 3 sold" etc. are sales pitches, not a sale.
NOT_SOLD_RE = re.compile(
    r"\b(must|will|to|need|needs|wants?|be|get|getting|being|it|them|this|sold as is|sold as-is)\s+(be\s+|it\s+)?sold"
    r"|\bsold as[ -]is\b|\b(\d+|two|three|four|five|six|seven|eight|nine|ten)( of \d+)? sold\b"
    r"|\bsold (out|fast|quickly|prior)\b|\bunless sold\b|\bunder contract on another\b", re.I)


def sold_reason(l):
    """Why a 'for sale' listing is probably already sold, or None."""
    text = f"{l['headline']} | {l['display_price']}"
    if SOLD_RE.search(NOT_SOLD_RE.sub("", text)):
        return "Marked sold / under contract"
    m = SALE_DATE_RE.search(l["display_price"])
    if m and m.group(3).lower() in MONTHS:
        listed = l["listed"] and datetime.fromisoformat(l["listed"].replace("Z", "+00:00")).date()
        today = datetime.now().date()
        year = (listed or today).year
        try:
            when = datetime(year, MONTHS.index(m.group(3).lower()) + 1, int(m.group(2))).date()
        except ValueError:
            return None
        if listed and when < listed:  # e.g. listed in Dec, auction in Feb
            when = when.replace(year=year + 1)
        if when < today:
            return f"{m.group(1).title()} date passed"
    return None


def apply_local_filters(listings, f):
    """Filters homes.co.nz can't do server-side."""
    out = []
    kw = [k.strip().lower() for k in (f.get("keywords") or "").split(",") if k.strip()]
    excl = [k.strip().lower() for k in (f.get("exclude") or "").split(",") if k.strip()]
    unknown_ok = bool(f.get("include_unknown_area"))
    for l in listings:
        l["sold_reason"] = sold_reason(l)
        if l["sold_reason"] and not f.get("show_likely_sold"):
            continue
        if f.get("beds_max") and l["beds"] and l["beds"] > int(f["beds_max"]):
            continue
        if f.get("cars_min") and (l["cars"] or 0) < int(f["cars_min"]):
            continue
        for field, lo_key, hi_key in (
            ("land_area", "land_min", "land_max"),
            ("floor_area", "floor_min", "floor_max"),
        ):
            lo, hi, v = _num(f.get(lo_key)), _num(f.get(hi_key)), l[field]
            if (lo or hi) and v is None:
                if not unknown_ok:
                    break
                continue
            if lo and v < lo or hi and v > hi:
                break
        else:
            if f.get("listed_within_days"):
                age = days_since(l["listed"])
                if age is None or age > float(f["listed_within_days"]):
                    continue
            if f.get("freehold_only") and l["ownership"].lower() != "freehold":
                continue
            if f.get("hide_auctions") and "auction" in l["display_price"].lower():
                continue
            text = (l["headline"] + " " + (l["address"] or "") + " " + l["display_price"]).lower()
            if kw and not any(k in text for k in kw):
                continue
            if excl and any(k in text for k in excl):
                continue
            out.append(l)
    return out


def in_area(l, area):
    # Some records carry a neighbouring area's ID, so the name must agree too.
    name = (area.get("name") or "").split(",")[0].strip().lower()
    if area.get("kind") == "city":
        return l["city_id"] == area["id"] and (not name or not l["city"] or l["city"].lower() == name)
    return l["suburb_id"] == area["id"] and (not name or not l["suburb"] or l["suburb"].lower() == name)


def fetch_area(area, f):
    """Listings inside one suburb/town. homes.co.nz has no suburb filter or boundary API, so
    search a box around its centre, keep listings tagged with that suburb, and grow the box
    while matches sit near its edge (i.e. the suburb probably extends further)."""
    lat, lng = area["lat"], area["lng"]
    half = 0.08 if area.get("kind") == "city" else 0.015  # degrees; ~1.7 km for a suburb
    for _ in range(6):
        box = {"n": lat + half, "s": lat - half, "e": lng + half * 1.3, "w": lng - half * 1.3}
        raw = fetch_listings(box, f)
        inside = [l for l in raw["listings"] if in_area(l, area)]
        margin = half * 0.15
        near_edge = any(
            l["lat"] is not None and (
                l["lat"] > box["n"] - margin or l["lat"] < box["s"] + margin
                or l["lng"] > box["e"] - margin * 1.3 or l["lng"] < box["w"] + margin * 1.3)
            for l in inside)
        if raw["truncated"] or not (near_edge or (not inside and half < 0.06)):
            break
        half *= 1.7
    return {**raw, "listings": inside}


def km_between(lat1, lng1, lat2, lng2):
    """Great-circle distance in km."""
    from math import asin, cos, radians, sin, sqrt
    dlat, dlng = radians(lat2 - lat1), radians(lng2 - lng1)
    a = sin(dlat / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(dlng / 2) ** 2
    return 6371 * 2 * asin(sqrt(a))


def radius_bounds(r):
    from math import cos, radians
    dlat = r["km"] / 111.0
    dlng = r["km"] / (111.0 * max(cos(radians(r["lat"])), 0.01))
    return {"n": r["lat"] + dlat, "s": r["lat"] - dlat, "e": r["lng"] + dlng, "w": r["lng"] - dlng}


def in_polygon(lat, lng, pts):
    """Ray casting: is (lat, lng) inside the polygon of [lat, lng] corners?"""
    inside = False
    j = len(pts) - 1
    for i in range(len(pts)):
        yi, xi = pts[i]
        yj, xj = pts[j]
        if (yi > lat) != (yj > lat) and lng < (xj - xi) * (lat - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def search(bounds, filters, mark_seen=True):
    areas = filters.get("areas") or []
    radius = filters.get("radius")
    if radius:
        # Fetch the square around the circle, then keep what's inside it.
        r = {"lat": float(radius["lat"]), "lng": float(radius["lng"]), "km": float(radius["km"])}
        raw = dict(fetch_listings(radius_bounds(r), filters))
        inside = []
        for l in raw["listings"]:
            if l["lat"] is None:
                continue
            d = km_between(r["lat"], r["lng"], l["lat"], l["lng"])
            if d <= r["km"]:
                inside.append({**l, "distance_km": round(d, 2)})
        raw["listings"] = inside
    elif filters.get("shape"):
        # Fetch the box around the drawn area, then keep what's inside it.
        pts = [(float(a), float(b)) for a, b in filters["shape"]["points"]]
        if len(pts) < 3:
            raise ValueError("A drawn area needs at least 3 corners")
        lats, lngs = [a for a, _ in pts], [b for _, b in pts]
        raw = dict(fetch_listings({"n": max(lats), "s": min(lats), "e": max(lngs), "w": min(lngs)}, filters))
        raw["listings"] = [l for l in raw["listings"]
                           if l["lat"] is not None and in_polygon(l["lat"], l["lng"], pts)]
    elif areas:
        raw = {"listings": [], "total": 0, "truncated": False}
        ids = set()
        for a in areas:
            r = fetch_area(a, filters)
            raw["listings"] += [l for l in r["listings"] if l["id"] not in ids]
            ids.update(l["id"] for l in r["listings"])
            raw["truncated"] |= r["truncated"]
        raw["total"] = len(raw["listings"])
    else:
        raw = fetch_listings(bounds, filters)
    matches = apply_local_filters(raw["listings"], filters)
    now = time.time()
    with _lock:
        seen = load_json(SEEN_FILE, {})
        first_run = not seen
        for l in matches:
            first = seen.get(l["id"])
            l["first_seen"] = first or now
            # "unseen" = the app has never shown you this listing before
            l["unseen"] = first is None and not first_run
            if first is None and mark_seen:
                seen[l["id"]] = now
        if mark_seen:
            save_json(SEEN_FILE, seen)
    matches.sort(key=lambda l: l["listed"] or "", reverse=True)
    return {
        "listings": matches,
        "fetched": len(raw["listings"]),
        "total": raw["total"],
        "truncated": raw["truncated"],
    }


def load_ratings():
    """{listing_id: {rating, note, listing, updated}}. Old starred shortlist becomes 'potential'."""
    if not os.path.exists(RATINGS_FILE) and os.path.exists(SHORTLIST_FILE):
        ratings = {
            lid: {"rating": "potential", "note": l.pop("note", "") or "", "updated": l.pop("saved_at", time.time()),
                  "listing": l}
            for lid, l in load_json(SHORTLIST_FILE, {}).items()
        }
        save_json(RATINGS_FILE, ratings)
        os.replace(SHORTLIST_FILE, SHORTLIST_FILE + ".migrated")
    return load_json(RATINGS_FILE, {})


# ---------------------------------------------------------------- saved-search check (CLI)

def notify(title, message):
    if sys.platform == "darwin":
        q = lambda s: json.dumps(s, ensure_ascii=False)  # AppleScript can't parse \u escapes
        script = f"display notification {q(message)} with title {q(title)}"
        subprocess.run(["osascript", "-e", script], check=False)


def push(title, message, click=None, subtitle=None, image=None):
    """Phone notification. Sent to every channel set up in the app's Saved searches tab:
    a Home Assistant webhook (forwarded to the HA phone app) and/or an ntfy topic."""
    st = load_json(SETTINGS_FILE, {})
    sent = False
    hook = (st.get("ha_webhook_url") or "").strip()
    if hook:
        body = {"title": title, "message": message}
        for k, v in (("url", click), ("subtitle", subtitle), ("image", image)):
            if v:
                body[k] = v
        req = urllib.request.Request(hook, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=15):
            sent = True
    topic = (st.get("ntfy_topic") or "").strip()
    if topic:
        server = "https://ntfy.sh"
        if topic.startswith("http"):  # a self-hosted ntfy: https://host/topic
            server, topic = topic.rstrip("/").rsplit("/", 1)
        msg = {"topic": topic, "title": title, "message": (subtitle + "\n" if subtitle else "") + message, "tags": ["house"]}
        if click:
            msg["click"] = click
        if image:
            msg["attach"] = image
        req = urllib.request.Request(server + "/", data=json.dumps(msg).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=15):
            sent = True
    return sent


def record_alerts(search_name, listings):
    """Keep homes you were alerted about, so the app can show them after filters (e.g. "listed
    within 24 hours") would hide them. Last 60 days, at most 200."""
    now = time.time()
    with _lock:
        alerts = load_json(ALERTS_FILE, [])
        ids = {a["listing"]["id"] for a in alerts}
        for l in listings:
            if l["id"] not in ids:
                snap = {k: v for k, v in l.items() if k not in ("unseen", "first_seen")}
                alerts.insert(0, {"time": now, "search": search_name, "listing": snap})
        alerts = [a for a in alerts if now - a["time"] < 60 * 86400][:200]
        save_json(ALERTS_FILE, alerts)


def new_for_search(s, listings, seen, alerted, ratings):
    """Homes this saved search hasn't told you about. Having shown up in the app since the search
    was saved doesn't count as told (opening the app re-runs your last search). Skipped: homes
    already alerted, already rated, or already seen when you saved or last edited the search."""
    since = s.get("edited") or s.get("created") or 0
    return [l for l in listings
            if l["id"] not in alerted
            and not (ratings.get(l["id"]) or {}).get("rating")
            and not (l["id"] in seen and seen[l["id"]] <= since)]


def check_saved_searches():
    searches = load_json(SEARCHES_FILE, [])
    if not searches:
        print("No saved searches yet. Save one from the web app first.")
        return
    alerted = load_json(ALERTED_FILE, None)
    if alerted is None:  # first run with this file: start from the alerts already sent
        alerted = {a["listing"]["id"]: a["time"] for a in load_json(ALERTS_FILE, [])}
    total_new, checked = 0, {}
    for s in searches:
        res = search(s["bounds"], s["filters"], mark_seen=False)
        new = new_for_search(s, res["listings"], load_json(SEEN_FILE, {}), alerted, load_ratings())
        print(f"\n== {s['name']}: {len(res['listings'])} matches, {len(new)} new")
        for l in new:
            print(f"  NEW  {l['address']}  | {l['beds'] or '?'}bd {l['baths'] or '?'}ba "
                  f"| land {int(l['land_area']) if l['land_area'] else '?'}m² "
                  f"| {l['display_price']} (est {l['estimate'] or '?'})\n       {l['url']}")
        for l in new:
            alerted[l["id"]] = time.time()
        if new:
            record_alerts(s["name"], new)
            save_json(ALERTED_FILE, alerted)
        checked[s["name"]] = time.time()
        total_new += len(new)
        if new:
            notify("House4Sale", f"{len(new)} new listing(s) for “{s['name']}”")
            def facts(l):
                return " · ".join(x for x in (
                    f"{l['beds']} bed" if l["beds"] else "", f"{l['baths']} bath" if l["baths"] else "",
                    f"land {int(l['land_area'])} m²" if l["land_area"] else "",
                    l["display_price"] or "price on request") if x)
            first = new[0]
            if len(new) == 1:
                title, subtitle, message = f"🏡 New listing · {s['name']}", first["address"].split(",")[0] + (f", {first['suburb']}" if first["suburb"] else ""), facts(first)
            else:
                title = f"🏡 {len(new)} new listings · {s['name']}"
                subtitle = f"{first['address'].split(',')[0]} and {len(new) - 1} more"
                message = "\n".join(f"{l['address'].split(',')[0]}: {facts(l)}" for l in new[:5])
                if len(new) > 5:
                    message += f"\n…and {len(new) - 5} more"
            try:
                push(title, message, first["url"] if len(new) == 1 else None, subtitle, first.get("image"))
            except Exception as e:
                print("Push notification failed:", e)
    save_json(ALERTED_FILE, alerted)
    # re-read both files: the app may have changed them while this was running
    seen = load_json(SEEN_FILE, {})
    for i, t in alerted.items():
        seen.setdefault(i, t)
    save_json(SEEN_FILE, seen)
    searches = load_json(SEARCHES_FILE, [])
    for s in searches:
        if s["name"] in checked:
            s["last_checked"] = checked[s["name"]]
    save_json(SEARCHES_FILE, searches)
    print(f"\nDone. {total_new} new listing(s).")


WATCHED = ("potential", "good", "excellent")


def short_money(v):
    if not v:
        return ""
    return f"${v / 1e6:.2f}".rstrip("0").rstrip(".") + "M" if v >= 1e6 else f"${round(v / 1e3)}K"


def refresh_rated(min_age=30 * 60):  # well under the 2-hourly timer, so its jitter never skips a run
    """Re-check homes you rated Potential/Good/Excellent on homes.co.nz: still for sale, sold
    (and for how much, once the price is public), or off the market. The result is stored on
    the rating as "market"; a phone alert goes out when one sells and again when its price shows up."""
    now = time.time()
    with _lock:
        todo = {k: v for k, v in load_ratings().items()
                if v.get("rating") in WATCHED and (v.get("listing") or {}).get("lat") is not None}
    changed = False
    for lid, v in todo.items():
        m = dict(v.get("market") or {})
        if m.get("status") == "sold" and m.get("sold_price"):
            continue  # final: sold and the price is known
        if now - m.get("checked", 0) < min_age:
            continue
        l = v["listing"]
        try:
            x = lookup_address(l["lat"], l["lng"], title=l.get("address") or "")
        except Exception as e:
            print("Status check failed for", l.get("address"), e)
            continue
        m["checked"] = now
        if x and x["exact"]:
            status, price, date = x["status"], x.get("price") if x["status"] == "sold" else None, x.get("status_date")
            m.update({"likely": x.get("sold_reason") if status == "for_sale" else None,
                      "url": x.get("url") or m.get("url"), "source": "homes.co.nz"})
            # homes.co.nz often shows "$TBC" for weeks after an auction; realestate.co.nz usually has the
            # price within a day. Ask it whenever the home has (or may have) sold without a known price.
            if not price and (status != "for_sale" or m["likely"]):
                try:
                    re_sale = realestate_sale(l, m)
                except Exception as e:
                    print("realestate.co.nz check failed for", l.get("address"), e)
                    re_sale = None
                if re_sale:
                    status, price, date = "sold", re_sale["price"], re_sale["date"]
                    m.update({"source": "realestate.co.nz", "source_url": re_sale["url"]})
            sold = status == "sold"
            when_my = ""
            if sold and date:
                try:
                    when_my = datetime.fromisoformat(date.replace("Z", "+00:00")).strftime(" %b %Y")
                except ValueError:
                    pass
            m.update({
                "status": status,
                "text": (f"Sold{when_my}" + (f" for ${price:,.0f}" if price else " · price not public yet")) if sold
                        else x["status_text"],
                "date": date if sold else None,
                "sold_price": f"${price:,.0f}" if price else "",
                "sold_short": short_money(price) if price else "",
            })
            # phone alerts: once when it sells, once when the price becomes public
            sent = set(m.get("notified") or [])
            name = (l.get("address") or "").split(",")[0]
            label = WATCHED_LABELS.get(v["rating"], "")
            when = ""
            if m["date"]:
                try:
                    when = datetime.fromisoformat(m["date"].replace("Z", "+00:00")).strftime("%-d %b")
                except ValueError:
                    pass
            if sold and "sold" not in sent:
                msg = (f"Sold {when} for {m['sold_price']}." if m["sold_price"]
                       else f"Sold {when}. The price isn't public yet; you'll get another alert when it is.")
                if not m["sold_price"] or "price" not in sent:
                    _safe_push(f"🏷️ Sold · {name}", msg + f" You rated it {label}.", m.get("source_url") or m["url"], l.get("suburb"), l.get("image"))
                sent.add("sold")
                if m["sold_price"]:
                    sent.add("price")
            elif sold and m["sold_price"] and "price" not in sent:
                _safe_push(f"🏷️ Sold price · {name}", f"Sold {when} for {m['sold_price']} (from {m.get('source', 'homes.co.nz')}). You rated it {label}.",
                           m.get("source_url") or m["url"], l.get("suburb"), l.get("image"))
                sent.add("price")
            m["notified"] = sorted(sent)
        with _lock:
            ratings = load_ratings()
            if lid in ratings:
                ratings[lid]["market"] = m
                save_json(RATINGS_FILE, ratings)
                changed = True
        time.sleep(0.3)  # be polite
    return changed


RE_HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                            "(KHTML, like Gecko) Chrome/130 Safari/537.36"}
RE_SALE_RE = re.compile(r'\\?"salesHistory\\?":\[\{\\?"__typename\\?":\\?"Sale\\?",\\?"saleDate\\?":\\?"(\d{4}-\d\d-\d\d)\\?"'
                        r'.{0,80}?\\?"salePrice\\?":(\d+)')


def realestate_sale(l, m):
    """The latest sale of this home on realestate.co.nz, if it happened after it was listed:
    {"price", "date", "url"} or None. Unofficial: reads the property page the website shows."""
    street = (l.get("address") or "").split(",")[0].strip().lower()
    suburb = (l.get("suburb") or "").strip().lower()
    if not m.get("re_url"):
        q = urllib.parse.quote(f"{street} {suburb}".strip())
        req = urllib.request.Request(f"https://platform.realestate.co.nz/search/v1/properties/smart?q={q}",
                                     headers={**RE_HEADERS, "Accept": "application/json"})
        hits = json.loads(urllib.request.urlopen(req, timeout=20).read()).get("data") or []
        hit = next((h for h in hits if (h.get("street-address") or "").lower() == street
                    and (not suburb or (h.get("suburb") or "").lower() == suburb)), None)
        if not hit:
            return None
        m["re_url"] = f"https://www.realestate.co.nz/property/{hit['address-slug']}/{hit['short-id']}"
    req = urllib.request.Request(m["re_url"], headers={**RE_HEADERS, "Accept": "text/html"})
    page = urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "replace")
    found = RE_SALE_RE.search(page)
    if not found:
        return None
    date, price = found.group(1), int(found.group(2))
    listed = (l.get("listed") or "")[:10]
    if listed and date < listed:
        return None  # an older sale, not this one
    if not listed and days_since(date + "T00:00:00Z") > 180:
        return None
    return {"price": price, "date": date, "url": m["re_url"]}


WATCHED_LABELS = {"potential": "Potential", "good": "Good", "excellent": "Excellent"}


def _safe_push(*a):
    try:
        push(*a)
    except Exception as e:
        print("Push notification failed:", e)


# ---------------------------------------------------------------- web server
def page_version():
    """Changes whenever the page does, so windows left open can tell they're out of date."""
    with open(os.path.join(STATIC_DIR, "index.html"), "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()[:12]



class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _json(self, data, status=200):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def _wrap(self, fn):
        try:
            fn()
        except urllib.error.HTTPError as e:
            self._json({"error": f"homes.co.nz returned HTTP {e.code}"}, 502)
        except urllib.error.URLError as e:
            self._json({"error": f"Could not reach homes.co.nz: {e.reason}"}, 502)
        except Exception as e:  # noqa: BLE001
            self._json({"error": str(e)}, 500)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        if u.path in ("/", "/index.html"):
            with open(os.path.join(STATIC_DIR, "index.html"), "rb") as f:
                body = f.read()
            body = body.replace(b"__VERSION__", page_version().encode())
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif u.path.startswith("/static/"):
            # icons and the web-app manifest; only plain file names inside static/
            name = u.path[len("/static/"):]
            types = {".svg": "image/svg+xml", ".png": "image/png", ".json": "application/manifest+json"}
            ext = os.path.splitext(name)[1]
            path = os.path.join(STATIC_DIR, name)
            if "/" in name or name.startswith(".") or ext not in types or not os.path.isfile(path):
                return self.send_error(404)
            with open(path, "rb") as f:
                body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", types[ext])
            self.send_header("Cache-Control", "max-age=86400")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif u.path == "/api/address":
            g = lambda k: q.get(k, [""])[0]
            self._wrap(lambda: self._json(lookup_address(float(g("lat")), float(g("lng")), g("property_id") or None, g("title"))))
        elif u.path == "/api/typeahead":
            self._wrap(lambda: self._json(typeahead(q.get("q", [""])[0])))
        elif u.path == "/api/searches":
            self._json(load_json(SEARCHES_FILE, []))
        elif u.path == "/api/ratings":
            with _lock:
                self._json(load_ratings())
        elif u.path == "/api/settings":
            self._json(load_json(SETTINGS_FILE, {}))
        elif u.path == "/api/version":
            self._json({"version": page_version()})
        elif u.path == "/api/alerts":
            self._json(load_json(ALERTS_FILE, []))
        else:
            self.send_error(404)

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        if u.path == "/api/search":
            def run():
                b = self._body()
                self._json(search(b["bounds"], b.get("filters") or {}))
            self._wrap(run)
        elif u.path == "/api/searches":
            b = self._body()
            with _lock:
                # "replace" = the name of a saved search being edited: overwrite it in place
                # (it may have been renamed). Otherwise a same-named search is replaced.
                old = b.get("replace") or b["name"]
                searches = load_json(SEARCHES_FILE, [])
                prev = next((s for s in searches if s["name"] == old), None)
                entry = {**(prev or {}), "name": b["name"], "bounds": b["bounds"], "filters": b["filters"]}
                entry.setdefault("created", time.time())
                if prev:
                    entry["edited"] = time.time()
                searches = [entry if s is prev else s for s in searches
                            if s is prev or s["name"] != b["name"]]
                if not prev:
                    searches.append(entry)
                save_json(SEARCHES_FILE, searches)
            self._json(searches)
        elif u.path == "/api/notify-test":
            def run():
                if not push("🏡 House4Sale test", "Notifications work. New homes in your saved searches will show up like this.",
                            subtitle="Test notification"):
                    raise ValueError("No notification channel saved yet")
                self._json({"ok": True})
            self._wrap(run)
        elif u.path == "/api/settings":
            b = self._body()
            with _lock:
                settings = {**load_json(SETTINGS_FILE, {}), **b}
                save_json(SETTINGS_FILE, settings)
            self._json(settings)
        elif u.path == "/api/ratings/refresh":
            def run():
                refresh_rated(min_age=3600)
                with _lock:
                    self._json(load_ratings())
            self._wrap(run)
        elif u.path == "/api/ratings":
            # body: {listing, rating: one of RATINGS or null to clear, note?}
            b = self._body()
            lid = b["listing"]["id"]
            with _lock:
                ratings = load_ratings()
                prev = ratings.get(lid, {})
                rating = b.get("rating", prev.get("rating"))
                note = b.get("note", prev.get("note", ""))
                if rating not in RATINGS and not note:
                    ratings.pop(lid, None)
                else:
                    ratings[lid] = {"rating": rating if rating in RATINGS else None, "note": note,
                                    "updated": time.time(), "listing": b["listing"]}
                    if prev.get("market"):
                        ratings[lid]["market"] = prev["market"]
                save_json(RATINGS_FILE, ratings)
            self._json(ratings)
        else:
            self.send_error(404)

    def do_DELETE(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        if u.path == "/api/searches":
            name = q.get("name", [""])[0]
            with _lock:
                searches = [s for s in load_json(SEARCHES_FILE, []) if s["name"] != name]
                save_json(SEARCHES_FILE, searches)
            self._json(searches)
        else:
            self.send_error(404)


def serve():
    httpd = ThreadingHTTPServer((HOST, PORT), Handler)
    url = f"http://localhost:{PORT}"
    print(f"House4Sale running at {url}  (Ctrl+C to stop)")
    if not os.environ.get("NO_BROWSER"):
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nBye.")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "check":
        check_saved_searches()
        refresh_rated()
    else:
        serve()

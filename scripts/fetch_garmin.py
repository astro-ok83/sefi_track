"""Fetch the latest S/V Sefi position from Garmin MapShare and write data/*.json.

Runs from GitHub Actions, triggered every ~5 minutes by cron-job.org. Never invents data: if the feed
fails, the old position is kept and 'feedError' is set so the site can show it.

Every point Garmin returns is also kept forever in data/log/YYYY-MM.csv (never trimmed).
One-time history import:  python scripts/fetch_garmin.py --backfill 2026-10-01
"""
import csv
import json
import os
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

MAPSHARE_ID = "josefavrunin"
FEED_URL = "https://share.garmin.com/Feed/Share/" + MAPSHARE_ID
POS_PATH = os.path.join("data", "position.json")
TRACK_PATH = os.path.join("data", "track.json")
LOG_DIR = os.path.join("data", "log")
HISTORY_DAYS = 7          # how much history to ask Garmin for on each run
MAX_TRACK_POINTS = 3000   # track.json only (what the site draws); the log keeps everything
LOG_FIELDS = ["timestamp_utc", "lat", "lon", "speed_kts", "course_deg", "course",
              "valid_fix", "emergency", "event", "text"]

KML = "{http://www.opengis.net/kml/2.2}"
COMPASS = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
           "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path, data) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
        f.write("\n")


def find(el, tag):
    """Namespace-tolerant find. Uses explicit None checks: an XML element with
    no children is falsy, so `a.find(x) or a.find(y)` silently returns None."""
    hit = el.find(".//" + KML + tag)
    if hit is None:
        hit = el.find(".//" + tag)
    return hit


def findall(el, tag):
    return el.findall(".//" + KML + tag) + el.findall(".//" + tag)


def first_number(raw):
    m = re.search(r"-?[0-9]+(?:\.[0-9]+)?", raw or "")
    return float(m.group(0)) if m else None


def speed_kts(raw):
    val = first_number(raw)
    if val is None:
        return None
    low = (raw or "").lower()
    if "km/h" in low or "kph" in low:
        val *= 0.539957
    elif "mph" in low:
        val *= 0.868976
    return round(val, 1)


def course(raw):
    deg = first_number(raw)
    if deg is None:
        return None, None
    return round(deg), COMPASS[int((deg % 360) / 22.5 + 0.5) % 16]


def is_true(raw):
    return (raw or "").strip().lower() in ("true", "yes", "1")


def parse_points(kml_bytes):
    root = ET.fromstring(kml_bytes)
    points = []
    for pm in findall(root, "Placemark"):
        point = find(pm, "Point")          # skip the LineString track placemark
        if point is None:
            continue
        coords = find(point, "coordinates")
        when = find(pm, "when")
        if coords is None or not (coords.text or "").strip() or when is None:
            continue
        parts = coords.text.strip().split(",")
        ext = {}
        for d in findall(pm, "Data"):
            v = find(d, "value")
            if d.get("name") and v is not None and v.text is not None:
                ext[d.get("name")] = v.text.strip()
        deg, compass = course(ext.get("Course"))
        points.append({
            "lat": round(float(parts[1]), 6),
            "lon": round(float(parts[0]), 6),
            "timestamp": when.text.strip(),
            "speedKts": speed_kts(ext.get("Velocity")),
            "courseDeg": deg,
            "course": compass,
            "emergency": is_true(ext.get("In Emergency")),
            "validFix": ext.get("Valid GPS Fix", "True").lower() != "false",
            "event": ext.get("Event", ""),
            "text": ext.get("Text", ""),
        })
    points.sort(key=lambda p: p["timestamp"])
    return points


def fetch_points(d1, d2=None):
    url = f"{FEED_URL}?d1={d1}" + (f"&d2={d2}" if d2 else "")
    req = urllib.request.Request(url, headers={"User-Agent": "SefiTracker/2.0"})
    with urllib.request.urlopen(req, timeout=180) as resp:
        return parse_points(resp.read())


def log_row(p):
    return {
        "timestamp_utc": p["timestamp"], "lat": p["lat"], "lon": p["lon"],
        "speed_kts": "" if p["speedKts"] is None else p["speedKts"],
        "course_deg": "" if p["courseDeg"] is None else p["courseDeg"],
        "course": p["course"] or "",
        "valid_fix": "true" if p["validFix"] else "false",
        "emergency": "true" if p["emergency"] else "false",
        "event": p["event"], "text": p["text"],
    }


def append_log(points):
    """Merge points into data/log/YYYY-MM.csv (one row per timestamp, sorted). Returns rows added."""
    by_month = {}
    for p in points:
        by_month.setdefault(p["timestamp"][:7], []).append(log_row(p))
    added = 0
    for month, rows in by_month.items():
        path = os.path.join(LOG_DIR, f"{month}.csv")
        existing = {}
        if os.path.exists(path):
            with open(path, newline="", encoding="utf-8") as f:
                existing = {r["timestamp_utc"]: r for r in csv.DictReader(f)}
        new = list({r["timestamp_utc"]: r for r in rows if r["timestamp_utc"] not in existing}.values())
        if not new:
            continue
        for r in new:
            existing[r["timestamp_utc"]] = r
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=LOG_FIELDS, lineterminator="\n")
            w.writeheader()
            for ts in sorted(existing):
                w.writerow({k: existing[ts].get(k, "") for k in LOG_FIELDS})
        added += len(new)
    return added


def backfill(start):
    """Import the whole MapShare history into the log, one year at a time."""
    year, total = int(start[:4]), 0
    while year <= now_utc().year:
        d1 = f"{start[:10]}T00:00Z" if year == int(start[:4]) else f"{year}-01-01T00:00Z"
        d2 = f"{year + 1}-01-01T00:00Z"
        pts = fetch_points(d1, d2)
        n = append_log(pts)
        total += n
        print(f"{year}: {len(pts)} points from Garmin, {n} new in log")
        year += 1
    print(f"Backfill done: {total} rows added to {LOG_DIR}/")


def main() -> None:
    if len(sys.argv) > 2 and sys.argv[1] == "--backfill":
        backfill(sys.argv[2])
        return
    position = load_json(POS_PATH, {})
    track = load_json(TRACK_PATH, [])
    position["checkedAt"] = iso(now_utc())

    d1 = (now_utc() - timedelta(days=HISTORY_DAYS)).strftime("%Y-%m-%dT%H:%MZ")
    try:
        points = fetch_points(d1)
    except Exception as e:  # network error, bad XML, password-protected feed...
        position["feedError"] = f"{type(e).__name__}: {e}"[:200]
        save_json(POS_PATH, position)
        print("Feed error, kept previous position:", position["feedError"])
        return

    position.pop("feedError", None)
    try:
        logged = append_log(points)   # every point, valid or not, kept forever
        if logged:
            print(f"Log: {logged} new rows in {LOG_DIR}/")
    except Exception as e:            # never let the log block the live position
        print("Log write failed:", e)
    good = [p for p in points if p["validFix"]]
    if not good:
        save_json(POS_PATH, position)
        print(f"Feed returned no valid positions in the last {HISTORY_DAYS} days.")
        return

    latest = good[-1]
    last_msg = next((p for p in reversed(points) if p["text"]), None)
    position.update({
        "boat": "S/V Sefi",
        "mmsi": "261006251",
        "lat": latest["lat"],
        "lon": latest["lon"],
        "speedKts": latest["speedKts"],
        "courseDeg": latest["courseDeg"],
        "course": latest["course"],
        "timestamp": latest["timestamp"],
        "emergency": any(p["emergency"] for p in points[-3:]),
        "lastMessage": last_msg["text"] if last_msg else "",
        "lastMessageTime": last_msg["timestamp"] if last_msg else "",
        "source": "Garmin MapShare",
    })
    for stale_key in ("status", "battery", "messages", "displayTime", "elevationFt", "tracker"):
        position.pop(stale_key, None)   # old hard-coded fields

    seen = {p["t"] for p in track}
    for p in good:
        if p["timestamp"] not in seen:
            track.append({"lat": p["lat"], "lon": p["lon"], "t": p["timestamp"]})
    track.sort(key=lambda p: p["t"])
    track = track[-MAX_TRACK_POINTS:]

    save_json(POS_PATH, position)
    save_json(TRACK_PATH, track)
    print(f"Latest fix {latest['lat']}, {latest['lon']} at {latest['timestamp']}; "
          f"{len(good)} points in feed, {len(track)} in track.")


if __name__ == "__main__":
    main()

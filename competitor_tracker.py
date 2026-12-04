#!/usr/bin/env python3
"""Competitor ad tracker (Python 3.12, standard library only).

Commands: init, import <file.csv>, poll, selftest (more are added step by step).
Usage: python competitor_tracker.py init
"""
import argparse
import csv
import hashlib
import json
import os
import re
import sqlite3
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

DB_PATH = Path(os.environ.get("TRACKER_DB", "data/tracker.db"))
COMPETITORS_FILE = Path("competitors.json")

# One row per competitor.
# One row per ad. is_active = 1 if the ad was seen in the latest check.
# events logs every change: appeared / stopped / returned.
# snapshots records each CSV import or API poll, so changes can be inferred.
SCHEMA = """
CREATE TABLE IF NOT EXISTS competitors (
    name     TEXT PRIMARY KEY,
    page_id  TEXT
);
CREATE TABLE IF NOT EXISTS ads (
    ad_id               TEXT PRIMARY KEY,
    competitor          TEXT NOT NULL,
    first_seen          TEXT,
    last_seen           TEXT,
    is_active           INTEGER DEFAULT 1,
    creative_text       TEXT,
    headline            TEXT,
    cta                 TEXT,
    link                TEXT,
    platforms           TEXT,
    start_date_reported TEXT,
    stop_date_reported  TEXT,
    source              TEXT,
    FOREIGN KEY (competitor) REFERENCES competitors(name)
);
CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ad_id      TEXT NOT NULL,
    event_type TEXT NOT NULL CHECK (event_type IN ('appeared','stopped','returned')),
    timestamp  TEXT NOT NULL,
    FOREIGN KEY (ad_id) REFERENCES ads(ad_id)
);
CREATE TABLE IF NOT EXISTS snapshots (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    competitor TEXT NOT NULL,
    taken_at   TEXT NOT NULL,
    source     TEXT NOT NULL
);
"""


def init_db():
    """Create data/tracker.db, its tables, and load competitors.json."""
    DB_PATH.parent.mkdir(exist_ok=True)
    names = json.loads(COMPETITORS_FILE.read_text())["competitors"]
    with sqlite3.connect(DB_PATH) as db:
        db.executescript(SCHEMA)
        for c in names:
            db.execute(
                "INSERT OR IGNORE INTO competitors (name, page_id) VALUES (?, ?)",
                (c["name"], c.get("page_id", "")),
            )
    print(f"Database ready at {DB_PATH} with {len(names)} competitors.")


# ---------- CSV import (manual route) ----------

# Ad Library exports use different column names; map the common variants.
COLUMN_VARIANTS = {
    "ad_id":               ["ad id", "ad_id", "library id", "ad library id", "ad archive id", "id"],
    "competitor":          ["page name", "competitor", "advertiser", "page", "page_name"],
    "creative_text":       ["ad creative body", "creative text", "body", "ad text", "text", "primary text"],
    "headline":            ["headline", "title", "link title", "ad creative link title"],
    "cta":                 ["cta", "call to action", "cta text", "ad creative link caption"],
    "link":                ["link", "url", "ad link", "ad snapshot url", "snapshot url", "ad library url"],
    "platforms":           ["platforms", "publisher platforms", "publisher_platforms", "platform"],
    "start_date_reported": ["start date", "started running on", "ad delivery start time", "start_date", "start"],
    "stop_date_reported":  ["end date", "stop date", "ad delivery stop time", "end_date", "stop_date", "end"],
}


def clean_header(h):
    """Lowercase and strip punctuation so 'Ad Creative Body' matches 'ad_creative_body'."""
    return re.sub(r"[^a-z0-9]+", " ", h.lower()).strip()


def map_row(row):
    """Turn one CSV row (any column names) into our standard field names."""
    lookup = {clean_header(k): (v or "").strip() for k, v in row.items() if k}
    out = {}
    for field, variants in COLUMN_VARIANTS.items():
        out[field] = next((lookup[clean_header(v)] for v in variants if lookup.get(clean_header(v))), "")
    return out


def find_competitor(db, name):
    """Match a name to an existing competitor (ignoring case); add it if new."""
    for (existing,) in db.execute("SELECT name FROM competitors"):
        if existing.lower() == name.lower():
            return existing
    db.execute("INSERT INTO competitors (name, page_id) VALUES (?, '')", (name,))
    return name


def snapshot_time(path, date_arg):
    """Snapshot date: --date, else a YYYY-MM-DD in the file name, else now."""
    text = date_arg or (re.search(r"\d{4}-\d{2}-\d{2}", Path(path).name) or [None])[0]
    if text:
        return datetime.fromisoformat(text).strftime("%Y-%m-%dT%H:%M:%S")
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def log_event(db, ad_id, event_type, ts):
    db.execute("INSERT INTO events (ad_id, event_type, timestamp) VALUES (?, ?, ?)", (ad_id, event_type, ts))


def apply_snapshot(db, competitor, ads, ts, source):
    """Compare a list of ads seen NOW with the database and log appeared/stopped/returned."""
    counts = {"appeared": 0, "stopped": 0, "returned": 0, "unchanged": 0}
    db.execute("INSERT INTO snapshots (competitor, taken_at, source) VALUES (?, ?, ?)", (competitor, ts, source))
    seen_ids = set()
    for ad in ads:
        seen_ids.add(ad["ad_id"])
        row = db.execute("SELECT is_active FROM ads WHERE ad_id = ?", (ad["ad_id"],)).fetchone()
        if row is None:  # never seen before -> appeared
            db.execute(
                """INSERT INTO ads (ad_id, competitor, first_seen, last_seen, is_active, creative_text,
                   headline, cta, link, platforms, start_date_reported, stop_date_reported, source)
                   VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (ad["ad_id"], competitor, ts, ts, ad["creative_text"], ad["headline"], ad["cta"],
                 ad["link"], ad["platforms"], ad["start_date_reported"], ad["stop_date_reported"], source))
            log_event(db, ad["ad_id"], "appeared", ts)
            counts["appeared"] += 1
        elif row[0] == 0:  # was stopped, now visible again -> returned
            db.execute("UPDATE ads SET is_active = 1, last_seen = ? WHERE ad_id = ?", (ts, ad["ad_id"]))
            log_event(db, ad["ad_id"], "returned", ts)
            counts["returned"] += 1
        else:  # still running
            db.execute("UPDATE ads SET last_seen = ? WHERE ad_id = ?", (ts, ad["ad_id"]))
            counts["unchanged"] += 1
    # Active ads that are missing from this snapshot -> stopped
    active = db.execute("SELECT ad_id FROM ads WHERE competitor = ? AND is_active = 1", (competitor,)).fetchall()
    for (ad_id,) in active:
        if ad_id not in seen_ids:
            db.execute("UPDATE ads SET is_active = 0 WHERE ad_id = ?", (ad_id,))
            log_event(db, ad_id, "stopped", ts)
            counts["stopped"] += 1
    return counts


def import_csv(path, date_arg=None, competitor_arg=None):
    """Read one CSV export and treat it as a dated snapshot."""
    ts = snapshot_time(path, date_arg)
    by_competitor = {}  # competitor -> {ad_id: ad}  (dict also skips duplicate rows)
    with open(path, newline="", encoding="utf-8-sig") as f:
        for raw in csv.DictReader(f):
            ad = map_row(raw)
            name = competitor_arg or ad["competitor"]
            if not name:
                raise SystemExit("No competitor found. Add --competitor \"Name\" or a 'Page name' column.")
            if not ad["ad_id"]:  # no id in the export: build a stable one from the content
                key = f"{name}|{ad['creative_text']}|{ad['headline']}|{ad['start_date_reported']}"
                ad["ad_id"] = "csv-" + hashlib.sha1(key.encode()).hexdigest()[:12]
            by_competitor.setdefault(name, {}).setdefault(ad["ad_id"], ad)
    DB_PATH.parent.mkdir(exist_ok=True)
    with sqlite3.connect(DB_PATH) as db:
        db.executescript(SCHEMA)
        for name, ads in by_competitor.items():
            comp = find_competitor(db, name)
            c = apply_snapshot(db, comp, list(ads.values()), ts, "csv")
            print(f"{comp} @ {ts[:10]}: {len(ads)} ads | appeared {c['appeared']}, "
                  f"stopped {c['stopped']}, returned {c['returned']}, unchanged {c['unchanged']}")


# ---------- Meta Ad Library API (poll) ----------

API_VERSION = os.environ.get("META_API_VERSION", "v23.0")  # change here if Meta retires this version
API_FIELDS = ("id,page_name,ad_creative_bodies,ad_creative_link_titles,ad_creative_link_captions,"
              "ad_delivery_start_time,ad_delivery_stop_time,ad_snapshot_url,publisher_platforms")


def first(value):
    """The API returns lists for text fields; keep the first item."""
    return value[0] if isinstance(value, list) and value else (value or "")


def parse_api_ad(item):
    """Turn one API result into our standard ad fields."""
    return {
        "ad_id": str(item.get("id", "")),
        "creative_text": first(item.get("ad_creative_bodies")),
        "headline": first(item.get("ad_creative_link_titles")),
        "cta": first(item.get("ad_creative_link_captions")),
        "link": item.get("ad_snapshot_url", ""),
        "platforms": ";".join(item.get("publisher_platforms") or []),
        "start_date_reported": item.get("ad_delivery_start_time", ""),
        "stop_date_reported": item.get("ad_delivery_stop_time", ""),
    }


def fetch_active_ads(page_id, token):
    """Get all currently active ads of one Facebook page (follows pagination)."""
    query = urllib.parse.urlencode({
        "access_token": token, "search_page_ids": page_id, "ad_active_status": "ACTIVE",
        "ad_reached_countries": '["ALL"]', "fields": API_FIELDS, "limit": 100})
    url = f"https://graph.facebook.com/{API_VERSION}/ads_archive?{query}"
    ads = []
    for _ in range(20):  # safety limit: at most 20 pages
        try:
            with urllib.request.urlopen(url, timeout=30) as resp:
                data = json.load(resp)
        except urllib.error.HTTPError as e:
            # Show Meta's error message only (never the URL, it contains the token)
            try:
                msg = json.load(e)["error"]["message"]
            except Exception:
                msg = "no details"
            raise RuntimeError(f"Meta API error {e.code}: {msg}") from None
        except Exception as e:
            raise RuntimeError(f"Could not reach Meta API ({type(e).__name__})") from None
        ads += [parse_api_ad(i) for i in data.get("data", [])]
        url = data.get("paging", {}).get("next")
        if not url:
            return ads
    raise RuntimeError("Too many result pages; stopped to be safe")


def poll():
    """Check every competitor that has a page_id and log appeared/stopped/returned."""
    token = os.environ.get("META_AD_LIBRARY_TOKEN", "").strip()
    if not token:
        print("No META_AD_LIBRARY_TOKEN set, so the API poll is skipped. "
              "That is fine: the CSV import route works without a token.")
        return
    DB_PATH.parent.mkdir(exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    with sqlite3.connect(DB_PATH) as db:
        db.executescript(SCHEMA)
        for name, page_id in db.execute("SELECT name, page_id FROM competitors").fetchall():
            if not page_id:
                print(f"{name}: no page_id in competitors.json yet, skipped.")
                continue
            try:
                ads = [a for a in fetch_active_ads(page_id, token) if a["ad_id"]]
            except RuntimeError as e:
                # Do NOT update the database on errors, or every ad would look "stopped".
                print(f"::warning::{name}: {e}. Nothing changed for this competitor.")
                continue
            ads = list({a["ad_id"]: a for a in ads}.values())  # drop duplicates
            c = apply_snapshot(db, name, ads, ts, "api")
            print(f"{name} @ {ts}: {len(ads)} ads | appeared {c['appeared']}, stopped {c['stopped']}, "
                  f"returned {c['returned']}, unchanged {c['unchanged']}")


# ---------- Self test with sample data ----------

def selftest():
    """Import 3 sample snapshots into a throwaway database and show the events."""
    global DB_PATH
    DB_PATH = Path(tempfile.mkdtemp()) / "test.db"  # your real data/tracker.db is not touched
    files = sorted(Path("sample").glob("*.csv"))
    if not files:
        raise SystemExit("No sample CSVs found in sample/")
    for f in files:
        print(f"--- importing {f.name}")
        import_csv(f)
    print("--- events log")
    with sqlite3.connect(DB_PATH) as db:
        for ad_id, ev, ts in db.execute("SELECT ad_id, event_type, timestamp FROM events ORDER BY id"):
            print(f"{ts[:10]}  {ev:<9} {ad_id}")
        # Also check the API parser with a made-up API answer (no internet needed)
        fake = {"id": "9001", "ad_creative_bodies": ["Test body"], "ad_creative_link_titles": ["Test title"],
                "ad_snapshot_url": "https://example.com/9001", "publisher_platforms": ["facebook", "instagram"],
                "ad_delivery_start_time": "2026-12-05"}
        db.execute("INSERT OR IGNORE INTO competitors (name, page_id) VALUES ('TestCo', '')")
        c = apply_snapshot(db, "TestCo", [parse_api_ad(fake)], "2026-12-06T10:00:00", "api")
        print("--- API parser test:", parse_api_ad(fake)["platforms"], "|", c)


def main():
    parser = argparse.ArgumentParser(description="Competitor ad tracker")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="create the database")
    imp = sub.add_parser("import", help="import an Ad Library CSV export as a snapshot")
    imp.add_argument("file", help="path to the CSV file")
    imp.add_argument("--date", help="snapshot date YYYY-MM-DD (default: date in file name, else today)")
    imp.add_argument("--competitor", help="competitor name if the CSV has no page-name column")
    sub.add_parser("poll", help="fetch active ads from the Meta Ad Library API")
    sub.add_parser("selftest", help="run a tiny test with the files in sample/")
    args = parser.parse_args()
    if args.command == "init":
        init_db()
    elif args.command == "import":
        import_csv(args.file, args.date, args.competitor)
    elif args.command == "poll":
        poll()
    elif args.command == "selftest":
        selftest()


if __name__ == "__main__":
    main()

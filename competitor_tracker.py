#!/usr/bin/env python3
"""Competitor ad tracker (Python 3.12, standard library only).

Commands: init, import <file.csv>, poll, report, selftest.
Usage: python competitor_tracker.py init
"""
import argparse
import csv
import hashlib
import json
import os
import re
import sqlite3
import statistics
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from difflib import SequenceMatcher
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
                # new competitor: add it; existing one: update page_id when competitors.json has one
                """INSERT INTO competitors (name, page_id) VALUES (?, ?)
                   ON CONFLICT(name) DO UPDATE SET page_id = excluded.page_id
                   WHERE excluded.page_id != ''""",
                (c["name"], c.get("page_id", "")),
            )
        # Drop competitors removed from competitors.json, but only if they have no tracked ads (data is never deleted)
        keep = [c["name"] for c in names]
        marks = ",".join("?" * len(keep))
        db.execute(f"DELETE FROM competitors WHERE name NOT IN ({marks}) "
                   "AND name NOT IN (SELECT competitor FROM ads)", keep)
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


# ---------- Report ----------

IST = timedelta(hours=5, minutes=30)  # we show launch days/hours in Indian time
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
MIN_LAUNCHES_PER_HOUR = 20  # an hour is only suggested with at least this many observed launches
DISCLAIMER = ("Launch times are inferred from when this tracker first saw an ad, not from Meta's exact "
              "publish time. Hourly polling gives roughly one-hour accuracy for API data and day-level "
              "accuracy for CSV imports.")


def parse_date(text):
    """Read a date from the formats Ad Library exports use. Returns None if unreadable."""
    text = (text or "").strip()
    for fmt, size in (("%Y-%m-%d", 10), ("%d/%m/%Y", 10), ("%b %d, %Y", None), ("%B %d, %Y", None),
                      ("%d %b %Y", None), ("%d %B %Y", None)):
        try:
            return datetime.strptime(text[:size] if size else text, fmt).date()
        except ValueError:
            continue
    return None


def group_creatives(texts):
    """Group near-duplicate ad texts (80% similar or more). Returns a list of group sizes."""
    groups = []  # each group: [representative_text, size]
    for t in texts:
        norm = re.sub(r"\s+", " ", t.lower()).strip()
        for g in groups:
            if norm and SequenceMatcher(None, norm, g[0]).ratio() >= 0.8:
                g[1] += 1
                break
        else:
            groups.append([norm, 1])
    return [g[1] for g in groups]


def cell(text, limit=70):
    """Make text safe for a markdown table cell."""
    text = re.sub(r"\s+", " ", text or "").replace("|", "/").strip()
    return text if len(text) <= limit else text[: limit - 1] + "\u2026"


def build_report(db, now):
    """Read the database and return (report_markdown, schedule_dict)."""
    comps = [r[0] for r in db.execute("SELECT name FROM competitors ORDER BY rowid")]
    all_days, all_hours = [0] * 7, [0] * 24  # launches across all competitors
    out = ["# Competitor Ad Report", "", f"Generated: {now.strftime('%Y-%m-%d %H:%M')} UTC", ""]
    timing = []
    for name in comps:
        ads = db.execute("""SELECT ad_id, first_seen, last_seen, is_active, creative_text, headline, link,
                            start_date_reported, source FROM ads WHERE competitor = ?""", (name,)).fetchall()
        if not ads:
            out += [f"## {name}", "", "No ads tracked yet.", ""]
            timing.append(f"- **{name}**: no data yet.")
            continue
        baseline = db.execute("SELECT MIN(taken_at) FROM snapshots WHERE competitor = ?", (name,)).fetchone()[0]
        weekdays, hours, longevity, rows, skipped = [0] * 7, [0] * 24, [], [], 0
        for ad_id, first_seen, last_seen, active, text, headline, link, start, source in ads:
            seen_first = datetime.fromisoformat(first_seen) + IST
            seen_last = datetime.fromisoformat(last_seen) + IST
            # Launch day: Meta's reported start date if we have it, else the day we first saw it
            # (but ads present in our very first snapshot were already running, so skip those).
            launch_day = parse_date(start)
            if launch_day is None and first_seen != baseline:
                launch_day = seen_first.date()
            if launch_day is None:
                skipped += 1
            else:
                weekdays[launch_day.weekday()] += 1
            # Launch hour: only for ads our hourly API polling first saw after the baseline.
            if source == "api" and first_seen != baseline:
                hours[seen_first.hour] += 1
            start_day = launch_day or seen_first.date()
            days = max(0, (seen_last.date() - start_day).days)
            longevity.append(days)
            rows.append((days, ad_id, "active" if active else "stopped", headline, text, link))
        for i in range(7):
            all_days[i] += weekdays[i]
        for i in range(24):
            all_hours[i] += hours[i]
        sizes = group_creatives([r[4] for r in rows])
        n_active = sum(1 for a in ads if a[3])
        out += [f"## {name}", "",
                f"- Active ads: {n_active}",
                f"- Ads tracked in total: {len(ads)}",
                f"- Median ad longevity (days): {statistics.median(longevity):g}",
                f"- Longest running ad (days): {max(longevity)}",
                f"- Creative groups: {len(sizes)} (largest group: {max(sizes)} ad{'s' if max(sizes) != 1 else ''})", "",
                "**Launches by weekday**", "", "| Day | Launches |", "|---|---|"]
        out += [f"| {WEEKDAYS[i]} | {weekdays[i]} |" for i in range(7)]
        out += ["", "**Top surviving ads**", "", "| Ad ID | Days running | Status | Headline | Text |", "|---|---|---|---|---|"]
        for days, ad_id, status, headline, text, link in sorted(rows, key=lambda r: -r[0])[:5]:
            out.append(f"| {cell(ad_id, 20)} | {days} | {status} | {cell(headline, 40)} | {cell(text)} |")
        out.append("")
        top_day = max(range(7), key=lambda i: weekdays[i])
        line = (f"- **{name}**: most launches on {WEEKDAYS[top_day]} ({weekdays[top_day]} of {sum(weekdays)})"
                if sum(weekdays) else f"- **{name}**: no launches with a known day yet")
        line += f"; hour-level launches seen (API only): {sum(hours)}"
        if skipped:
            line += f"; {skipped} ads without a start date are not counted"
        timing.append(line)
    out += ["## Timing (inferred)", "", DISCLAIMER, "",
            "Weekday counts use Meta's reported start date when available. Days and hours are in Indian time (IST).", ""]
    out += timing + ["", "**Launches by hour, all competitors (IST, API data only)**", ""]
    seen_hours = [f"{h:02d}:00 = {all_hours[h]}" for h in range(24) if all_hours[h]]
    out += [", ".join(seen_hours) if seen_hours else "No hour-level data yet.", ""]

    # --- suggested schedule for MY ads: copy the days/hours where competitors launch most ---
    total_hour_launches = sum(all_hours)
    best_days = [(WEEKDAYS[i], all_days[i]) for i in sorted(range(7), key=lambda i: -all_days[i])[:3] if all_days[i]]
    good_hours = [h for h in sorted(range(24), key=lambda h: -all_hours[h])[:3] if all_hours[h] >= MIN_LAUNCHES_PER_HOUR]
    schedule = {
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "timezone": "Asia/Kolkata (IST, UTC+5:30)",
        "min_launches_per_hour": MIN_LAUNCHES_PER_HOUR,
        "recommended_days": {
            "status": "ok" if best_days else "not enough data yet",
            "days": [{"day": d, "launches": n} for d, n in best_days]},
        "recommended_hours": {
            "status": "ok" if good_hours else "not enough data yet",
            "hours_prior": total_hour_launches,  # hour-level launches observed so far
            "hours": [{"hour": f"{h:02d}:00-{h:02d}:59", "launches": all_hours[h]} for h in good_hours]},
        "hour_counts": {f"{h:02d}": all_hours[h] for h in range(24) if all_hours[h]},
    }
    return "\n".join(out) + "\n", schedule


def stamp_free(text):
    """Remove the 'generated' timestamps so we can tell if anything real changed."""
    return re.sub(r'^Generated: .*$|"generated_at": ".*"', "", text, flags=re.M)


def report(out_dir="."):
    """Write report.md and suggested_schedule.json into out_dir (only if the content really changed)."""
    if not DB_PATH.exists():
        raise SystemExit("No database yet. Run: python competitor_tracker.py init")
    with sqlite3.connect(DB_PATH) as db:
        text, schedule = build_report(db, datetime.now(timezone.utc))
    out = Path(out_dir)
    new_files = {"report.md": text, "suggested_schedule.json": json.dumps(schedule, indent=2) + "\n"}
    for filename, content in new_files.items():
        path = out / filename
        if path.exists() and stamp_free(path.read_text(encoding="utf-8")) == stamp_free(content):
            print(f"{path}: no changes")  # keeps the hourly workflow from making empty commits
        else:
            path.write_text(content, encoding="utf-8")
            print(f"{path}: written")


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
        # 22 made-up launches seen at 04:30 UTC (= 10:00 IST) to show the 20-launch rule working
        base = parse_api_ad(fake)
        many = [dict(base, ad_id=f"api-{i}", creative_text=f"Different ad text number {i} about topic {i * 7}")
                for i in range(22)]
        apply_snapshot(db, "TestCo", [base], "2026-12-07T04:30:00", "api")
        apply_snapshot(db, "TestCo", [base] + many, "2026-12-08T04:30:00", "api")
    out_dir = Path(tempfile.mkdtemp())
    report(out_dir)
    print("--- suggested_schedule.json")
    print((out_dir / "suggested_schedule.json").read_text())
    print("--- report.md (Scaler + TestCo parts, first lines)")
    print("\n".join((out_dir / "report.md").read_text().splitlines()[:30]))


def main():
    parser = argparse.ArgumentParser(description="Competitor ad tracker")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="create the database")
    imp = sub.add_parser("import", help="import an Ad Library CSV export as a snapshot")
    imp.add_argument("file", help="path to the CSV file")
    imp.add_argument("--date", help="snapshot date YYYY-MM-DD (default: date in file name, else today)")
    imp.add_argument("--competitor", help="competitor name if the CSV has no page-name column")
    sub.add_parser("poll", help="fetch active ads from the Meta Ad Library API")
    sub.add_parser("report", help="write report.md and suggested_schedule.json")
    sub.add_parser("selftest", help="run a tiny test with the files in sample/")
    args = parser.parse_args()
    if args.command == "init":
        init_db()
    elif args.command == "import":
        import_csv(args.file, args.date, args.competitor)
    elif args.command == "poll":
        poll()
    elif args.command == "report":
        report()
    elif args.command == "selftest":
        selftest()


if __name__ == "__main__":
    main()

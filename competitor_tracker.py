#!/usr/bin/env python3
"""Competitor ad tracker (Python 3.12, standard library only).

Step 1: folder layout + database schema. Commands are added step by step.
Usage: python competitor_tracker.py init
"""
import argparse
import json
import sqlite3
from pathlib import Path

DB_PATH = Path("data/tracker.db")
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


def main():
    parser = argparse.ArgumentParser(description="Competitor ad tracker")
    parser.add_argument("command", choices=["init"], help="init = create the database")
    args = parser.parse_args()
    if args.command == "init":
        init_db()


if __name__ == "__main__":
    main()

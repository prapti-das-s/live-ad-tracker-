# Live Ad Tracker

Tracks when competitors launch Meta (Facebook/Instagram) ads and which ads survive longest,
so GenAI People can time and shape its own ads.

## Folder layout
- `competitor_tracker.py`: the tracker (Python 3.12, standard library only)
- `competitors.json`: the competitors we watch
- `data/tracker.db`: SQLite database (kept in the repo)
- `imports/`: drop Ad Library CSV exports here (processed ones move to `imports/done/`)
- `.github/workflows/`: hourly automation (Step 5)
- `dashboard/`: static website for Vercel (Step 6)

## Commands (added step by step)
- `python competitor_tracker.py init`: create the database (available now)
- `import <file.csv>`: import a manual Ad Library CSV export (Step 2)
- `poll`: fetch ads from the Meta Ad Library API (Step 3)
- `report`: write `report.md` and `suggested_schedule.json` (Step 4)

## Secrets
The Meta token is only ever stored as the GitHub repository secret `META_AD_LIBRARY_TOKEN`. Never put it in a file.

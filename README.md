# Live Ad Tracker

Tracks when competitors launch Meta (Facebook/Instagram) ads and which ads survive longest,
so GenAI People can time and shape its own ads.

## Folder layout
- `competitor_tracker.py`: the tracker (Python 3.12, standard library only)
- `competitors.json`: the competitors we watch
- `sample/`: sample CSVs for the test
- `data/tracker.db`: SQLite database (kept in the repo)
- `imports/`: drop Ad Library CSV exports here (processed ones move to `imports/done/`)
- `.github/workflows/`: hourly automation (Step 5)
- `dashboard/`: static website for Vercel (Step 6)

## Commands (added step by step)
- `python competitor_tracker.py init`: create the database (available now)
- `python competitor_tracker.py import imports/scaler_2026-12-03.csv`: import an Ad Library CSV export as a dated snapshot.
  The date comes from the file name (YYYY-MM-DD), or use `--date 2026-12-03`. If the CSV has no page-name column, add `--competitor "Scaler"`.
  Ads that appear, disappear or come back between snapshots are logged as appeared / stopped / returned.
- `python competitor_tracker.py selftest`: tiny test using the files in `sample/` (uses a throwaway database, your real data is not touched)
- `python competitor_tracker.py poll`: fetch active ads from the Meta Ad Library API for every competitor that has a `page_id` in `competitors.json`.
  Needs the environment variable `META_AD_LIBRARY_TOKEN`; without it, it prints a friendly message and exits normally.
  Note: Meta's API does not return ads that run only in India, so use the CSV route for those.
- `python competitor_tracker.py report`: write `report.md` and `suggested_schedule.json` (files are only rewritten when the data changed).
  The suggested schedule only recommends an hour when at least 20 launches were seen in that hour (IST); otherwise it says "not enough data yet".
  Launch days use Meta's reported start date when the CSV has one; launch hours only come from hourly API polling.

## Secrets
The Meta token is only ever stored as the GitHub repository secret `META_AD_LIBRARY_TOKEN`. Never put it in a file.

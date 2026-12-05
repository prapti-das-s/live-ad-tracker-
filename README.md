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

## Automation (GitHub Actions)
`.github/workflows/track.yml` runs every hour (minute 17) and can be started by hand: **Actions tab > Track competitor ads > Run workflow**.
It polls the API (skipped cleanly with no token), imports any CSV files in `imports/` (then moves them to `imports/done/`), writes the report,
and commits `data/tracker.db`, `report.md` and `suggested_schedule.json` only if something changed.

- To use the API route, add a repository secret named `META_AD_LIBRARY_TOKEN` (Settings > Secrets and variables > Actions > New repository secret). The CSV route needs no token.
- To add a CSV: name it like `scaler_2026-12-03.csv` (competitor name + date), then on GitHub use Add file > Upload files into `imports/`. The next hourly run (or a manual run) picks it up.
- GitHub scheduled runs can be late by several minutes. On free repos, schedules pause after 60 days without repo activity; the hourly commits keep it alive.
- Hourly use is about 720 of the 2000 free minutes per month.

## Dashboard (dashboard/)
A plain static site (`index.html`, `style.css`, `app.js`): no frameworks, no build step. It reads `dashboard/data/report.md` and `dashboard/data/suggested_schedule.json`.

**These files contain DUMMY demo data only.** The Vercel site is public to anyone with the URL, even though this repo is private. The workflow never copies the real `report.md` or `suggested_schedule.json` into `dashboard/data/`; the real reports stay in the repo root.
The page shows a "Demo data" label for as long as it uses the demo files.

### Put it on Vercel (free)
1. Go to vercel.com and sign in with GitHub.
2. Click **Add New > Project**.
3. Pick the `live-ad-tracker-` repo (click Import; allow Vercel access to the repo if asked).
4. Set **Root Directory** to `dashboard` (click Edit next to it).
5. Leave everything else as is (no framework, no build command) and click **Deploy**.
Vercel redeploys on every commit.

Can't find Root Directory? The repo also has a `vercel.json` that sets the output directory to `dashboard`, so you can deploy with Root Directory left as `./`. Only the `dashboard` folder is published; the real reports in the repo root are not.

### View it on your own computer
Open a terminal inside the `dashboard` folder, run `python -m http.server`, then open http://localhost:8000.
(Opening `index.html` by double-click will not work, because browsers block loading the data files that way.)

# orbital-view-data

Static CelesTrak ISS GP feed for [Orbital View](https://marcelb-dev.github.io/orbital-view/). The six-hour element refresh lives here so the app repository stays free of data-only commits.

## Live endpoints

- CSV: https://marcelb-dev.github.io/orbital-view-data/iss-gp.csv
- Meta: https://marcelb-dev.github.io/orbital-view-data/iss-gp-meta.json

GitHub Pages publishes the files in `data/`. `data/.nojekyll` keeps Pages from running Jekyll on those static files.

## Pipeline

`.github/workflows/update-gp-data.yml` runs every 6 hours (`cron: '0 */6 * * *'`) and on `workflow_dispatch`. It fetches

`https://celestrak.org/NORAD/elements/gp.php?CATNR=25544&FORMAT=CSV`

with a dedicated User-Agent, a 30-second timeout, and retries. The download is accepted only when the CSV has the required GP headers, a NORAD `25544` row, a parseable ISO `EPOCH`, and finite numeric orbital elements. A transient CelesTrak HTTP 5xx or timeout keeps the last good files and exits 0 with a warning, unless the stored `EPOCH` is more than 24 hours old.

When `data/iss-gp.csv` changes, the workflow updates `data/iss-gp-meta.json` and commits to `main`. An identical CSV produces no commit. Because pushes made with the default `GITHUB_TOKEN` do not start other `on: push` workflows, a successful data commit calls `.github/workflows/deploy-pages.yml` so Pages republishes automatically. Human pushes to `main` still deploy through the Pages workflow directly.

## Meta JSON

```json
{
  "syncedAt": "2026-12-21T12:51:19Z"
}
```

| Field | Type | Description |
| --- | --- | --- |
| `syncedAt` | string | UTC ISO-8601 timestamp, truncated to seconds, for the last accepted CSV change. |

## Local checks

```bash
python3 -m unittest discover -s tests -v
python3 scripts/update_iss_gp.py
```

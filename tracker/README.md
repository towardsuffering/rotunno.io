# Florida Public Company Tracker: data pipeline

Nightly ingestion of every US-listed company headquartered in Florida from Financial Modeling Prep (Starter plan) into a DuckDB warehouse, exported as static JSON for the tracker page.

## Run it locally

```bash
python3 -m venv tracker/.venv
tracker/.venv/bin/pip install -r tracker/requirements.txt
tracker/.venv/bin/python tracker/ingest.py nightly   # FMP_API_KEY from env or .env
tracker/.venv/bin/python tracker/ingest.py status
```

Local output goes to `tracker/warehouse.duckdb` and `public/data/florida-tracker/` (both gitignored).

## Jobs

| Job | Scope | Refresh | Calls |
|---|---|---|---|
| `universe` | Every active US common stock (screener, 3 exchanges) | Sundays | 3 |
| `profiles` | All US listings plus peers; this is how HQ state is found | Stale after 7 days | ~4,200 first run, ~600/night after |
| `peers` | Florida companies | 7 days | ~1 per company |
| `fundamentals` | Florida companies and their peers: ratios, key metrics, income statement, 5 fiscal years | 7 days | 3 per symbol |
| `prices` | Florida companies plus SPY, daily OHLCV, 5 years, incremental from last stored date | Nightly | 1 per symbol |
| `news` | Florida companies, last 7 days, 5 tickers per call | Nightly | ~1 per 5 companies |
| `export` | `companies.json`, `benchmark.json`, `company/<SYMBOL>.json`, `health.json` | Nightly | 0 |
| `health` | Last runs succeeded, prices current, coverage thresholds; nonzero exit on failure | Nightly | 0 |

`profile-bulk` is not on Starter, so the Florida list comes from one profile call per US listing. The client holds itself to 280 calls a minute.

## Warehouse

See `schema.sql`. Loads are `INSERT OR REPLACE` on natural keys (`symbol, date`, `symbol, fiscal_year`, `symbol, url`), so any job can rerun safely. `ingest_run` logs each job's status, API calls and rows written, and the health check reads it. `fundamentals_annual.payload` keeps every field FMP returned.

## Schedule

`.github/workflows/florida-tracker.yml` runs daily at 09:15 UTC. It restores the warehouse from the `tracker-data` branch, runs `nightly`, and force-pushes a single-commit `tracker-data` branch with `warehouse.duckdb` and `florida-tracker/*.json`. It's one commit with no history, so the repo doesn't grow. The page can read the JSON from
`https://raw.githubusercontent.com/towardsuffering/rotunno.io/tracker-data/florida-tracker/companies.json`.

Requires the `FMP_API_KEY` Actions secret.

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
| `fundamentals` | Florida companies and their US peers: ratios, key metrics, income and cash flow statements, 5 fiscal years | 7 days | 4 per symbol |
| `prices` | Florida companies plus SPY, daily OHLCV, 5 years, incremental from last stored date | Nightly | 1 per symbol |
| `news` | Florida companies, last 7 days, 5 tickers per call | Nightly | ~1 per 5 companies |
| `snapshots` | Per-company API responses: returns (nightly), TTM ratios and metrics, Piotroski and Altman scores, analyst targets and ratings, earnings (weekly), growth (every 2 weeks); Florida companies also get insider trades, rating changes, estimates, dividends, segments and headcount | Rolling, within `SNAPSHOT_BUDGET` calls a night | ~9,000 |
| `market` | Treasury rates, sector performance, earnings and dividend calendars, market movers | Nightly | 7 |
| `careers` | Where each US public company worth $1B+ posts jobs (healthy list first): website scan, then the Greenhouse, Lever, Ashby and SmartRecruiters public APIs by name | New companies first; misses monthly, hits quarterly | 0 (no FMP calls) |
| `employers` | Private employers named in the Remotive, Himalayas, Jobicy and Remote OK feeds, plus a seed list of Northeast Florida and remote-first employers, checked against those job-board APIs; staffing agencies and gig platforms skipped | 300 names a night; misses retried after 60 days | 0 |
| `jobs` | Analyst and BI, and enablement and training openings from every board found (Greenhouse, Lever, Ashby, SmartRecruiters, and Workday read slowly, half the Workday boards each night), tagged Jacksonville, Florida, remote, US or abroad, with level and stated annual pay in USD | Nightly | 0 |
| `export` | `companies.json`, `benchmark.json`, `company/<SYMBOL>.json`, `health.json`, `jobs.json`, and `jobs-co/<SYMBOL>.json` (each healthy company's ratios against its industry and its 8 largest competitors) | Nightly | 0 |
| `health` | Last runs succeeded, prices current, coverage thresholds; nonzero exit on failure | Nightly | 0 |

`profile-bulk` is not on Starter, so the Florida list comes from one profile call per US listing. The client holds itself to 280 calls a minute.

## Warehouse

See `schema.sql`. Loads are `INSERT OR REPLACE` on natural keys (`symbol, date`, `symbol, fiscal_year`, `symbol, url`), so any job can rerun safely. `ingest_run` logs each job's status, API calls and rows written, and the health check reads it. `fundamentals_annual.payload` keeps every field FMP returned. The export adds revenue growth, FCF margin and FCF-to-net-income in one view (`metric_annual`) so company pages, peer tables and the screener use the same numbers.

## Schedule

`.github/workflows/florida-tracker.yml` runs daily at 09:15 UTC. It restores the warehouse from the `tracker-data` branch, runs `nightly`, and force-pushes a single-commit `tracker-data` branch with `warehouse.duckdb` and `florida-tracker/*.json`. It's one commit with no history, so the repo doesn't grow. The page can read the JSON from
`https://raw.githubusercontent.com/towardsuffering/rotunno.io/tracker-data/florida-tracker/companies.json`.

Requires the `FMP_API_KEY` Actions secret.

## Pages

Live: `/jobs/`. Parked (code kept, not built): the Florida tracker and the national screener live in
`src/pages/_florida-tracker/` and `src/pages/_screener.astro`. Astro skips files and folders that start with `_`;
rename them without the underscore and add nav links back to restore them.


- (parked) `/florida-tracker/`: every Florida company, filter by city and sector
- (parked) `/florida-tracker/<symbol>/`: price vs S&P 500, scorecard against peer medians, cash flow, five years of results, peers, news
- (parked) `/screener/`: every US listing, ranked on ~40 metrics with stacked conditions, presets, state filter and CSV
- `/jobs/`: analyst and enablement openings straight from employers' boards, ranked by location, freshness, pay and the company's standing against its industry, with save, applied and hide marks kept in the browser
- `/jobs/company/?s=<symbol or @board>`: one employer's openings; for public companies, every ratio against its industry and its largest competitors side by side

Ratio labels, formats and blog links live in `src/js/trackerMetrics.ts`.

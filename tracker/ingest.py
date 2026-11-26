"""Florida Public Company Tracker: ingestion, export and health check.

Usage:
    python tracker/ingest.py nightly          # everything that is due, then export + health
    python tracker/ingest.py <job> [...]      # universe | profiles | prices | fundamentals | peers | news | export | health
    python tracker/ingest.py status           # row counts and recent runs

Every job is incremental and keyed on natural keys, so reruns are safe.
Needs FMP_API_KEY in the environment (or in the repo's .env).
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import os
import sys
import tempfile
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import duckdb
import requests

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parent
DB_PATH = Path(os.environ.get("TRACKER_DB", ROOT / "warehouse.duckdb"))
EXPORT_DIR = Path(os.environ.get("TRACKER_EXPORT", REPO / "public" / "data" / "florida-tracker"))
BASE = "https://financialmodelingprep.com/stable/"

BENCHMARK = "SPY"
EXCHANGES = ("NYSE", "NASDAQ", "AMEX")
PRICE_YEARS = 5
FUNDAMENTAL_YEARS = 5
PROFILE_MAX_AGE_DAYS = 7
FUNDAMENTALS_MAX_AGE_DAYS = 7
PEERS_MAX_AGE_DAYS = 7
NEWS_LOOKBACK_DAYS = 7
CALLS_PER_MINUTE = int(os.environ.get("FMP_CALLS_PER_MINUTE", "280"))  # Starter cap is 300
WORKERS = 8


# --------------------------------------------------------------------------- FMP client


class PlanRestricted(RuntimeError):
    """FMP refused the symbol or endpoint on this plan (e.g. non-US listings on Starter)."""


class FMP:
    """Thread-safe FMP client with a per-minute rate limit, retries and a call counter."""

    def __init__(self, api_key: str, per_minute: int = CALLS_PER_MINUTE):
        self.key = api_key
        self.interval = 60.0 / per_minute
        self.lock = threading.Lock()
        self.next_slot = 0.0
        self.calls = 0
        self.session = requests.Session()

    def _wait(self) -> None:
        with self.lock:
            now = time.monotonic()
            slot = max(now, self.next_slot)
            self.next_slot = slot + self.interval
            self.calls += 1
        if slot > now:
            time.sleep(slot - now)

    def get(self, endpoint: str, **params):
        params["apikey"] = self.key
        for attempt in range(5):
            self._wait()
            try:
                r = self.session.get(BASE + endpoint, params=params, timeout=30)
            except requests.RequestException:
                time.sleep(2**attempt)
                continue
            if r.status_code == 429 or r.status_code >= 500:
                time.sleep(2**attempt * 2)
                continue
            if r.status_code in (401, 402, 403) or r.text.startswith(("Restricted", "Premium")):
                raise PlanRestricted(f"{endpoint}: not available on this plan ({r.status_code})")
            r.raise_for_status()
            data = r.json()
            if isinstance(data, dict) and "Error Message" in data:
                raise RuntimeError(f"{endpoint}: {data['Error Message']}")
            return data
        raise RuntimeError(f"{endpoint}: gave up after retries ({params.get('symbol') or params.get('symbols')})")


def load_api_key() -> str:
    key = os.environ.get("FMP_API_KEY")
    env = REPO / ".env"
    if not key and env.exists():
        for line in env.read_text().splitlines():
            if line.startswith("FMP_API_KEY="):
                key = line.split("=", 1)[1].strip().strip("'\"")
    if not key:
        sys.exit("FMP_API_KEY is not set")
    return key


# --------------------------------------------------------------------------- warehouse helpers


def connect() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(str(DB_PATH))
    con.execute((ROOT / "schema.sql").read_text())
    return con


def upsert(con, table: str, cols: list[str], rows: list[dict]) -> int:
    """INSERT OR REPLACE rows through a temp NDJSON file (much faster than executemany)."""
    if not rows:
        return 0
    types = dict(con.execute(
        "SELECT column_name, data_type FROM information_schema.columns WHERE table_name = ?", [table]
    ).fetchall())
    with tempfile.NamedTemporaryFile("w", suffix=".ndjson", delete=False) as f:
        for row in rows:
            f.write(json.dumps({c: row.get(c) for c in cols}, default=str) + "\n")
        path = f.name
    try:
        spec = ", ".join(f"'{c}': '{'VARCHAR' if types[c] == 'JSON' else types[c]}'" for c in cols)
        con.execute(
            f"INSERT OR REPLACE INTO {table} ({', '.join(cols)}) "
            f"SELECT {', '.join(cols)} FROM read_json('{path}', format='newline_delimited', columns={{{spec}}})"
        )
    finally:
        os.unlink(path)
    return len(rows)


@contextlib.contextmanager
def run_job(con, fmp: FMP | None, job: str):
    """Log a job to ingest_run. The body yields a dict; set stats['rows'] as it writes."""
    started = dt.datetime.now()
    calls0 = fmp.calls if fmp else 0
    run_id = con.execute(
        "INSERT INTO ingest_run (job, started_at, status) VALUES (?, ?, 'running') RETURNING run_id", [job, started]
    ).fetchone()[0]
    stats = {"rows": 0}
    try:
        yield stats
    except BaseException as e:
        con.execute(
            "UPDATE ingest_run SET finished_at=?, status='failed', api_calls=?, rows_written=?, error=? WHERE run_id=?",
            [dt.datetime.now(), (fmp.calls if fmp else 0) - calls0, stats["rows"], repr(e)[:2000], run_id],
        )
        raise
    con.execute(
        "UPDATE ingest_run SET finished_at=?, status='ok', api_calls=?, rows_written=? WHERE run_id=?",
        [dt.datetime.now(), (fmp.calls if fmp else 0) - calls0, stats["rows"], run_id],
    )
    took = (dt.datetime.now() - started).total_seconds()
    print(f"  {job}: {stats['rows']} rows, {(fmp.calls if fmp else 0) - calls0} calls, {took:.0f}s")


def fan_out(fn, items, label: str):
    """Run fn(item) across threads, yielding (item, result). Failures are reported, not fatal."""
    items = list(items)
    failures = restricted = 0
    with ThreadPoolExecutor(WORKERS) as pool:
        futures = {pool.submit(fn, it): it for it in items}
        for i, fut in enumerate(as_completed(futures), 1):
            item = futures[fut]
            try:
                yield item, fut.result()
            except PlanRestricted:  # expected for foreign listings; not a pipeline failure
                restricted += 1
            except Exception as e:  # one bad ticker should not sink the run
                failures += 1
                print(f"    {label} {item}: {e}", file=sys.stderr)
            if i % 250 == 0:
                print(f"    {label}: {i}/{len(items)}")
    if restricted:
        print(f"    {label}: skipped {restricted} not covered by the plan")
    if items and failures > max(5, len(items) * 0.2):
        raise RuntimeError(f"{label}: {failures} of {len(items)} requests failed")


def num(v):
    return None if v in (None, "", "None") else float(v)


def tracked_symbols(con) -> list[str]:
    return [r[0] for r in con.execute("SELECT symbol FROM florida_company ORDER BY symbol").fetchall()]


# --------------------------------------------------------------------------- jobs


def job_universe(con, fmp: FMP) -> None:
    """Pull every active US common stock from the screener (3 calls)."""
    with run_job(con, fmp, "universe") as stats:
        today = dt.date.today()
        rows = {}
        for ex in EXCHANGES:
            for r in fmp.get("company-screener", country="US", exchange=ex, isEtf="false",
                             isFund="false", isActivelyTrading="true", limit=10000):
                rows[r["symbol"]] = r
        if len(rows) < 1000:
            raise RuntimeError(f"screener returned only {len(rows)} symbols")
        existing = dict(con.execute("SELECT symbol, first_seen FROM universe").fetchall())
        stats["rows"] = upsert(con, "universe",
            ["symbol", "company_name", "exchange", "market_cap", "first_seen", "last_seen"],
            [{"symbol": s, "company_name": r.get("companyName"), "exchange": r.get("exchangeShortName"),
              "market_cap": num(r.get("marketCap")), "first_seen": existing.get(s, today), "last_seen": today}
             for s, r in rows.items()])


PROFILE_COLS = ["symbol", "company_name", "exchange", "sector", "industry", "ceo", "employees", "website",
                "address", "city", "state", "zip", "market_cap", "price", "beta", "ipo_date", "image",
                "description", "is_adr", "is_actively_trading", "profiled_at"]


def profile_row(p: dict, now) -> dict:
    emp = p.get("fullTimeEmployees")
    return {
        "symbol": p["symbol"], "company_name": p.get("companyName"), "exchange": p.get("exchange"),
        "sector": p.get("sector") or None, "industry": p.get("industry") or None, "ceo": p.get("ceo"),
        "employees": int(emp) if str(emp or "").isdigit() else None, "website": p.get("website"),
        "address": p.get("address"), "city": (p.get("city") or "").strip().title() or None,
        "state": (p.get("state") or "").strip().upper() or None, "zip": p.get("zip"),
        "market_cap": num(p.get("marketCap")), "price": num(p.get("price")), "beta": num(p.get("beta")),
        "ipo_date": p.get("ipoDate") or None, "image": p.get("image"), "description": p.get("description"),
        "is_adr": p.get("isAdr"), "is_actively_trading": p.get("isActivelyTrading"), "profiled_at": now,
    }


def job_profiles(con, fmp: FMP, max_age_days: int = PROFILE_MAX_AGE_DAYS) -> None:
    """Profile every US listing plus every peer whose profile is missing or stale.

    profile-bulk is not on the Starter plan, so this is one call per symbol. The first run
    is ~4,200 calls (~15 min); after that it spreads out because only stale rows refresh.
    """
    with run_job(con, fmp, "profiles") as stats:
        due = [r[0] for r in con.execute("""
            WITH wanted AS (
                SELECT symbol FROM universe WHERE last_seen >= current_date - 7
                UNION SELECT peer_symbol FROM peer
                UNION SELECT ?)
            SELECT w.symbol FROM wanted w LEFT JOIN company c USING (symbol)
            WHERE c.profiled_at IS NULL OR c.profiled_at < now() - to_days(?)
            ORDER BY w.symbol""", [BENCHMARK, max_age_days]).fetchall()]
        print(f"    profiles due: {len(due)}")
        now = dt.datetime.now()
        batch = []
        for sym, data in fan_out(lambda s: fmp.get("profile", symbol=s), due, "profile"):
            if data:
                batch.append(profile_row(data[0], now))
            if len(batch) >= 500:
                stats["rows"] += upsert(con, "company", PROFILE_COLS, batch)
                batch = []
        stats["rows"] += upsert(con, "company", PROFILE_COLS, batch)


def job_prices(con, fmp: FMP) -> None:
    """Daily bars for Florida companies and the benchmark, from each symbol's last stored date."""
    with run_job(con, fmp, "prices") as stats:
        floor = dt.date.today() - dt.timedelta(days=365 * PRICE_YEARS + 7)
        last = dict(con.execute("SELECT symbol, max(date) FROM price_daily GROUP BY symbol").fetchall())
        symbols = tracked_symbols(con) + [BENCHMARK]
        today = dt.date.today()
        todo = {s: (last[s] + dt.timedelta(days=1)) if s in last else floor for s in symbols}
        todo = {s: d for s, d in todo.items() if d <= today}
        now = dt.datetime.now()
        cols = ["symbol", "date", "open", "high", "low", "close", "volume", "vwap", "loaded_at"]
        batch = []
        for sym, data in fan_out(
            lambda s: fmp.get("historical-price-eod/full", symbol=s, **{"from": todo[s].isoformat()}),
            todo, "prices"):
            for b in data or []:
                batch.append({"symbol": sym, "date": b["date"], "open": num(b.get("open")), "high": num(b.get("high")),
                              "low": num(b.get("low")), "close": num(b.get("close")),
                              "volume": int(b["volume"]) if b.get("volume") is not None else None,
                              "vwap": num(b.get("vwap")), "loaded_at": now})
            if len(batch) >= 50000:
                stats["rows"] += upsert(con, "price_daily", cols, batch)
                batch = []
        stats["rows"] += upsert(con, "price_daily", cols, batch)


FUND_COLS = ["symbol", "fiscal_year", "period_end", "currency", "revenue", "net_income", "eps_diluted",
             "gross_margin", "operating_margin", "net_margin", "roe", "roa", "roic", "current_ratio",
             "debt_to_equity", "pe_ratio", "price_to_book", "ev_to_ebitda", "dividend_yield", "fcf_yield",
             "market_cap", "payload", "loaded_at"]


def fetch_fundamentals(fmp: FMP, sym: str) -> list[dict]:
    """Annual ratios, key metrics and income statement merged by fiscal year (3 calls)."""
    years: dict[int, dict] = defaultdict(dict)
    for endpoint in ("ratios", "key-metrics", "income-statement"):
        for r in fmp.get(endpoint, symbol=sym, period="annual", limit=FUNDAMENTAL_YEARS) or []:
            fy = r.get("fiscalYear")
            if fy and str(fy).isdigit():
                years[int(fy)].update({k: v for k, v in r.items() if v is not None})
    now = dt.datetime.now()
    out = []
    for fy, p in years.items():
        out.append({
            "symbol": sym, "fiscal_year": fy, "period_end": p.get("date"), "currency": p.get("reportedCurrency"),
            "revenue": num(p.get("revenue")), "net_income": num(p.get("netIncome")),
            "eps_diluted": num(p.get("epsDiluted")), "gross_margin": num(p.get("grossProfitMargin")),
            "operating_margin": num(p.get("operatingProfitMargin")), "net_margin": num(p.get("netProfitMargin")),
            "roe": num(p.get("returnOnEquity")), "roa": num(p.get("returnOnAssets")),
            "roic": num(p.get("returnOnInvestedCapital")), "current_ratio": num(p.get("currentRatio")),
            "debt_to_equity": num(p.get("debtToEquityRatio")), "pe_ratio": num(p.get("priceToEarningsRatio")),
            "price_to_book": num(p.get("priceToBookRatio")), "ev_to_ebitda": num(p.get("evToEBITDA")),
            "dividend_yield": num(p.get("dividendYield")), "fcf_yield": num(p.get("freeCashFlowYield")),
            "market_cap": num(p.get("marketCap")), "payload": json.dumps(p), "loaded_at": now,
        })
    return out


def job_fundamentals(con, fmp: FMP, max_age_days: int = FUNDAMENTALS_MAX_AGE_DAYS) -> None:
    """Five fiscal years for Florida companies and their peers, refreshed weekly."""
    with run_job(con, fmp, "fundamentals") as stats:
        due = [r[0] for r in con.execute("""
            WITH wanted AS (
                SELECT symbol FROM florida_company
                UNION SELECT p.peer_symbol FROM peer p JOIN company c ON c.symbol = p.peer_symbol
                      WHERE c.exchange IN ('NYSE', 'NASDAQ', 'AMEX'))  -- Starter serves US listings only
            SELECT w.symbol FROM wanted w
            LEFT JOIN (SELECT symbol, max(loaded_at) AS t FROM fundamentals_annual GROUP BY symbol) f USING (symbol)
            WHERE f.t IS NULL OR f.t < now() - to_days(?) ORDER BY 1""", [max_age_days]).fetchall()]
        print(f"    fundamentals due: {len(due)}")
        batch = []
        for _, rows in fan_out(lambda s: fetch_fundamentals(fmp, s), due, "fundamentals"):
            batch.extend(rows)
            if len(batch) >= 1000:  # save as it goes so progress is visible and a crash keeps work
                stats["rows"] += upsert(con, "fundamentals_annual", FUND_COLS, batch)
                batch = []
        stats["rows"] += upsert(con, "fundamentals_annual", FUND_COLS, batch)


def job_peers(con, fmp: FMP, max_age_days: int = PEERS_MAX_AGE_DAYS) -> None:
    with run_job(con, fmp, "peers") as stats:
        due = [r[0] for r in con.execute("""
            SELECT f.symbol FROM florida_company f
            LEFT JOIN (SELECT symbol, max(as_of) AS d FROM peer GROUP BY symbol) p USING (symbol)
            WHERE p.d IS NULL OR p.d < current_date - ? ORDER BY 1""", [max_age_days]).fetchall()]
        today = dt.date.today()
        for sym, data in fan_out(lambda s: fmp.get("stock-peers", symbol=s), due, "peers"):
            con.execute("DELETE FROM peer WHERE symbol = ?", [sym])
            stats["rows"] += upsert(con, "peer", ["symbol", "peer_symbol", "peer_name", "as_of"],
                [{"symbol": sym, "peer_symbol": p["symbol"], "peer_name": p.get("companyName"), "as_of": today}
                 for p in (data or []) if p.get("symbol") and p["symbol"] != sym])


def job_news(con, fmp: FMP) -> None:
    """Last week of stories for every Florida company, five tickers per call."""
    with run_job(con, fmp, "news") as stats:
        symbols = tracked_symbols(con)
        groups = [symbols[i:i + 5] for i in range(0, len(symbols), 5)]
        since = (dt.date.today() - dt.timedelta(days=NEWS_LOOKBACK_DAYS)).isoformat()
        now = dt.datetime.now()
        rows = []
        for _, data in fan_out(
            lambda g: fmp.get("news/stock", symbols=",".join(g), limit=250, **{"from": since}),
            [tuple(g) for g in groups], "news"):
            for n in data or []:
                if n.get("url") and n.get("symbol"):
                    rows.append({"symbol": n["symbol"], "url": n["url"], "published_at": n.get("publishedDate"),
                                 "title": n.get("title"), "publisher": n.get("publisher"), "site": n.get("site"),
                                 "image": n.get("image"), "summary": (n.get("text") or "")[:600], "loaded_at": now})
        stats["rows"] = upsert(con, "news", ["symbol", "url", "published_at", "title", "publisher", "site",
                                             "image", "summary", "loaded_at"], rows)


# --------------------------------------------------------------------------- export + health


def rows_as_dicts(con, sql: str, params=None) -> list[dict]:
    cur = con.execute(sql, params or [])
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, default=str, separators=(",", ":")))


FUND_EXPORT = ("fiscal_year, revenue, net_income, eps_diluted, gross_margin, operating_margin, net_margin, roe, roa, "
               "roic, current_ratio, debt_to_equity, pe_ratio, price_to_book, ev_to_ebitda, dividend_yield, fcf_yield")


def job_export(con) -> None:
    """Static JSON for the page: one index file plus one file per company."""
    with run_job(con, None, "export") as stats:
        index = rows_as_dicts(con, """
            WITH px AS (
                SELECT symbol, date, close,
                       row_number() OVER (PARTITION BY symbol ORDER BY date DESC) AS rn
                FROM price_daily),
            last AS (SELECT symbol, date, close FROM px WHERE rn = 1),
            prev AS (SELECT symbol, close FROM px WHERE rn = 2),
            yr AS (
                SELECT p.symbol, arg_max(p.close, p.date) AS close
                FROM price_daily p JOIN last l USING (symbol)
                WHERE p.date <= l.date - INTERVAL 1 YEAR GROUP BY p.symbol),
            fy AS (SELECT symbol, arg_max(fiscal_year, fiscal_year) AS fiscal_year,
                          arg_max(revenue, fiscal_year) AS revenue, arg_max(net_margin, fiscal_year) AS net_margin,
                          arg_max(pe_ratio, fiscal_year) AS pe_ratio
                   FROM fundamentals_annual GROUP BY symbol)
            SELECT c.symbol, c.company_name AS name, c.city, c.sector, c.industry, c.exchange, c.market_cap,
                   c.employees, c.image, l.date AS price_date, l.close AS price,
                   l.close / prev.close - 1 AS change_1d, l.close / yr.close - 1 AS change_1y,
                   fy.fiscal_year, fy.revenue, fy.net_margin, fy.pe_ratio
            FROM florida_company c
            LEFT JOIN last l USING (symbol) LEFT JOIN prev USING (symbol)
            LEFT JOIN yr USING (symbol) LEFT JOIN fy USING (symbol)
            ORDER BY c.market_cap DESC NULLS LAST""")

        out = EXPORT_DIR
        write_json(out / "companies.json", {"generated_at": dt.datetime.now().isoformat(timespec="seconds"),
                                            "benchmark": BENCHMARK, "companies": index})
        write_json(out / "benchmark.json", {"symbol": BENCHMARK, "prices": [
            [str(d), c] for d, c in con.execute(
                "SELECT date, close FROM price_daily WHERE symbol = ? ORDER BY date", [BENCHMARK]).fetchall()]})

        for co in index:
            s = co["symbol"]
            profile = rows_as_dicts(con, "SELECT * EXCLUDE (profiled_at) FROM company WHERE symbol = ?", [s])[0]
            peers = rows_as_dicts(con, f"""
                SELECT p.peer_symbol AS symbol, coalesce(c.company_name, p.peer_name) AS name, c.city, c.state,
                       c.market_cap, f.* EXCLUDE (symbol)
                FROM peer p LEFT JOIN company c ON c.symbol = p.peer_symbol
                LEFT JOIN (SELECT symbol, {FUND_EXPORT} FROM fundamentals_annual
                           QUALIFY row_number() OVER (PARTITION BY symbol ORDER BY fiscal_year DESC) = 1) f
                       ON f.symbol = p.peer_symbol
                WHERE p.symbol = ? AND c.exchange IN ('NYSE', 'NASDAQ', 'AMEX')
                ORDER BY c.market_cap DESC NULLS LAST""", [s])
            write_json(out / "company" / f"{s}.json", {
                "profile": profile,
                "prices": [[str(d), c, v] for d, c, v in con.execute(
                    "SELECT date, close, volume FROM price_daily WHERE symbol = ? ORDER BY date", [s]).fetchall()],
                "fundamentals": rows_as_dicts(con, f"SELECT {FUND_EXPORT} FROM fundamentals_annual "
                                                   "WHERE symbol = ? ORDER BY fiscal_year", [s]),
                "peers": peers,
                "news": rows_as_dicts(con, "SELECT published_at, title, publisher, site, url, image, summary "
                                           "FROM news WHERE symbol = ? ORDER BY published_at DESC LIMIT 25", [s]),
            })
        # drop files for companies that left the list
        keep = {f"{c['symbol']}.json" for c in index}
        for f in (out / "company").glob("*.json"):
            if f.name not in keep:
                f.unlink()
        stats["rows"] = len(index)
        write_json(out / "health.json", health_report(con))


def last_business_day(today: dt.date) -> dt.date:
    d = today - dt.timedelta(days=1)
    while d.weekday() >= 5:
        d -= dt.timedelta(days=1)
    return d


def health_report(con) -> dict:
    """Checks that the most recent nightly run worked and the data is fresh."""
    checks = []

    def check(name, ok, detail):
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    last_runs = rows_as_dicts(con, """
        SELECT job, arg_max(status, started_at) AS status, max(started_at) AS started_at,
               arg_max(error, started_at) AS error
        FROM ingest_run GROUP BY job""")
    by_job = {r["job"]: r for r in last_runs}
    for job in ("prices", "news", "export"):
        r = by_job.get(job)
        check(f"{job} last run", r and r["status"] in ("ok", "running"),
              f"{r['status']} at {r['started_at']}" + (f": {r['error']}" if r and r["error"] else "") if r else "never ran")

    n_fl = con.execute("SELECT count(*) FROM florida_company").fetchone()[0]
    check("florida companies", n_fl >= 100, f"{n_fl} companies")

    max_px = con.execute("SELECT max(date) FROM price_daily WHERE symbol = ?", [BENCHMARK]).fetchone()[0]
    # allow for market holidays: fresh if within 4 days of the last weekday
    fresh = max_px and (last_business_day(dt.date.today()) - max_px).days <= 4
    check("benchmark price fresh", fresh, f"latest {BENCHMARK} bar {max_px}")

    stale = con.execute("""
        SELECT count(*) FROM florida_company f
        LEFT JOIN (SELECT symbol, max(date) d FROM price_daily GROUP BY symbol) p USING (symbol)
        WHERE p.d IS NULL OR p.d < (SELECT max(date) FROM price_daily WHERE symbol = ?) - 7""",
        [BENCHMARK]).fetchone()[0]
    check("company prices current", n_fl and stale <= n_fl * 0.05, f"{stale} of {n_fl} behind the benchmark")

    no_fund = con.execute("""
        SELECT count(*) FROM florida_company WHERE symbol NOT IN (SELECT symbol FROM fundamentals_annual)""").fetchone()[0]
    check("fundamentals coverage", n_fl and no_fund <= n_fl * 0.15, f"{no_fund} of {n_fl} without annual data")

    return {"checked_at": dt.datetime.now().isoformat(timespec="seconds"),
            "ok": all(c["ok"] for c in checks), "checks": checks, "last_runs": last_runs}


def job_health(con) -> bool:
    rep = health_report(con)
    for c in rep["checks"]:
        print(f"  [{'ok' if c['ok'] else 'FAIL'}] {c['check']}: {c['detail']}")
    return rep["ok"]


def job_status(con) -> None:
    for t in ("universe", "company", "florida_company", "price_daily", "fundamentals_annual", "peer", "news"):
        print(f"  {t:22} {con.execute(f'SELECT count(*) FROM {t}').fetchone()[0]:>10,}")
    for r in con.execute("""SELECT run_id, job, status, strftime(started_at, '%Y-%m-%d %H:%M'), api_calls, rows_written
                            FROM ingest_run ORDER BY run_id DESC LIMIT 12""").fetchall():
        print("  ", *r)


# --------------------------------------------------------------------------- entry point


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("jobs", nargs="+", choices=["nightly", "universe", "profiles", "prices", "fundamentals",
                                                "peers", "news", "export", "health", "status"])
    args = ap.parse_args()
    sys.stdout.reconfigure(line_buffering=True)  # live progress in CI logs and redirected runs

    con = connect()
    needs_api = set(args.jobs) - {"export", "health", "status"}
    fmp = FMP(load_api_key()) if needs_api else None
    t0 = time.time()

    for job in args.jobs:
        print(f"> {job}")
        if job == "nightly":
            # universe weekly (Sundays) or when empty; the rest refresh only what is stale
            if dt.date.today().weekday() == 6 or not con.execute("SELECT count(*) FROM universe").fetchone()[0]:
                job_universe(con, fmp)
            job_profiles(con, fmp)
            job_peers(con, fmp)
            job_profiles(con, fmp)  # profiles for any newly listed peers
            job_fundamentals(con, fmp)
            job_prices(con, fmp)
            job_news(con, fmp)
            job_export(con)
            ok = job_health(con)
        elif job in ("export", "health", "status"):
            ok = {"export": lambda: job_export(con) or True, "health": lambda: job_health(con),
                  "status": lambda: job_status(con) or True}[job]()
        else:
            globals()[f"job_{job}"](con, fmp)
            ok = True
        if not ok:
            con.close()
            sys.exit(f"health check failed after {time.time() - t0:.0f}s")

    print(f"done in {time.time() - t0:.0f}s, {fmp.calls if fmp else 0} API calls")
    con.close()


if __name__ == "__main__":
    main()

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
import re
import sys
import tempfile
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import duckdb
import requests

import jobs as jobmod

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parent
DB_PATH = Path(os.environ.get("TRACKER_DB", ROOT / "warehouse.duckdb"))
EXPORT_DIR = Path(os.environ.get("TRACKER_EXPORT", REPO / "public" / "data" / "florida-tracker"))
BASE = "https://financialmodelingprep.com/stable/"

BENCHMARK = "SPY"
EXCHANGES = ("NYSE", "NASDAQ", "AMEX")
PRICE_YEARS = 5
FUNDAMENTAL_YEARS = 5
PROFILE_MAX_AGE_DAYS = 1  # daily: the national screener needs current price and market value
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
             "market_cap", "operating_cash_flow", "capex", "free_cash_flow", "buybacks", "dividends_paid",
             "stock_comp", "quick_ratio", "cash_ratio", "asset_turnover", "inventory_turnover",
             "receivables_turnover", "interest_coverage", "debt_to_assets", "net_debt_to_ebitda", "price_to_sales",
             "price_to_fcf", "earnings_yield", "payout_ratio", "ebitda_margin", "payload", "loaded_at"]


def fetch_fundamentals(fmp: FMP, sym: str) -> list[dict]:
    """Annual ratios, key metrics, income and cash flow statements merged by fiscal year (4 calls)."""
    years: dict[int, dict] = defaultdict(dict)
    for endpoint in ("ratios", "key-metrics", "income-statement", "cash-flow-statement"):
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
            "market_cap": num(p.get("marketCap")),
            "operating_cash_flow": num(p.get("operatingCashFlow")), "capex": num(p.get("capitalExpenditure")),
            "free_cash_flow": num(p.get("freeCashFlow")), "buybacks": num(p.get("commonStockRepurchased")),
            "dividends_paid": num(p.get("commonDividendsPaid", p.get("netDividendsPaid"))),
            "stock_comp": num(p.get("stockBasedCompensation")), "quick_ratio": num(p.get("quickRatio")),
            "cash_ratio": num(p.get("cashRatio")), "asset_turnover": num(p.get("assetTurnover")),
            "inventory_turnover": num(p.get("inventoryTurnover")),
            "receivables_turnover": num(p.get("receivablesTurnover")),
            "interest_coverage": num(p.get("interestCoverageRatio")), "debt_to_assets": num(p.get("debtToAssetsRatio")),
            "net_debt_to_ebitda": num(p.get("netDebtToEBITDA")), "price_to_sales": num(p.get("priceToSalesRatio")),
            "price_to_fcf": num(p.get("priceToFreeCashFlowRatio")), "earnings_yield": num(p.get("earningsYield")),
            "payout_ratio": num(p.get("dividendPayoutRatio")), "ebitda_margin": num(p.get("ebitdaMargin")),
            "payload": json.dumps(p), "loaded_at": now,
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
            LEFT JOIN (SELECT symbol, max(loaded_at) AS t, bool_or(payload LIKE '%"operatingCashFlow"%') AS has_cf
                       FROM fundamentals_annual GROUP BY symbol) f USING (symbol)
            WHERE f.t IS NULL OR f.t < now() - to_days(?) OR NOT f.has_cf ORDER BY 1""", [max_age_days]).fetchall()]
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


# --------------------------------------------------------------------------- snapshots (national)

# source: (endpoint, extra params, max age in days, scope). Scope "us" is every active US listing,
# "fl" is Florida companies only. Each run refreshes what is stale, oldest first, within a call budget,
# so weekly sources spread across the week instead of landing on one night.
SNAPSHOTS = {
    "price_change": ("stock-price-change", {}, 1, "us"),
    "ratios_ttm": ("ratios-ttm", {}, 7, "us"),
    "metrics_ttm": ("key-metrics-ttm", {}, 7, "us"),
    "growth": ("income-statement-growth", {"period": "annual", "limit": 1}, 14, "us"),
    "scores": ("financial-scores", {}, 7, "us"),
    "target": ("price-target-consensus", {}, 7, "us"),
    "grades": ("grades-consensus", {}, 7, "us"),
    "earnings": ("earnings", {"limit": 8}, 7, "us"),
    # Florida pages only
    "insider": ("insider-trading/search", {"limit": 40}, 7, "fl"),
    "grade_history": ("grades", {"limit": 20}, 7, "fl"),
    "estimates": ("analyst-estimates", {"period": "annual", "limit": 4}, 14, "fl"),
    "dividends": ("dividends", {"limit": 24}, 14, "fl"),
    "segments": ("revenue-product-segmentation", {"period": "annual"}, 30, "fl"),
    "employees": ("employee-count", {"limit": 10}, 30, "fl"),
}
SNAPSHOT_BUDGET = int(os.environ.get("SNAPSHOT_BUDGET", "10000"))  # calls per run, about 36 minutes


def job_snapshots(con, fmp: FMP, budget: int = SNAPSHOT_BUDGET, only: list[str] | None = None) -> None:
    """Refresh stale per-company snapshots, never-fetched first, within a call budget."""
    with run_job(con, fmp, "snapshots") as stats:
        us = [r[0] for r in con.execute("""
            SELECT u.symbol FROM universe u JOIN company c USING (symbol)
            WHERE u.last_seen >= current_date - 7 AND c.exchange IN ('NYSE', 'NASDAQ', 'AMEX')""").fetchall()]
        fl = tracked_symbols(con)
        sources = [s for s in SNAPSHOTS if not only or s in only]
        cap = dict(con.execute("SELECT symbol, coalesce(market_cap, 0) FROM company").fetchall())
        plan = {}
        for src in sources:
            endpoint, params, max_age, scope = SNAPSHOTS[src]
            universe = us if scope == "us" else fl
            last = dict(con.execute("SELECT symbol, fetched_at FROM snapshot WHERE source = ?", [src]).fetchall())
            cutoff = dt.datetime.now() - dt.timedelta(days=max_age) + dt.timedelta(hours=3)
            # never fetched first, then oldest; ties go to the largest companies
            due = sorted((s for s in universe if s not in last or last[s] < cutoff),
                         key=lambda s: (last.get(s, dt.datetime.min), -cap.get(s, 0)))
            # steady state: 1/max_age of the universe each night, plus 25% to work down any backlog
            plan[src] = {"due": due, "take": min(len(due), -(-len(universe) * 5 // (max_age * 4))), "n": len(universe)}
        # if the steady-state plan exceeds the budget, scale every source down evenly
        want = sum(p["take"] for p in plan.values())
        if want > budget:
            for p in plan.values():
                p["take"] = p["take"] * budget // want
        # leftover budget goes to backlog, shortest refresh cycle first
        spare = budget - sum(p["take"] for p in plan.values())
        for src in sorted(plan, key=lambda s: SNAPSHOTS[s][2]):
            extra = min(spare, len(plan[src]["due"]) - plan[src]["take"])
            plan[src]["take"] += extra
            spare -= extra

        for src in sources:
            endpoint, params, _, _ = SNAPSHOTS[src]
            due = plan[src]["due"][: plan[src]["take"]]
            print(f"    {src}: refreshing {len(due)} of {len(plan[src]['due'])} due ({plan[src]['n']} tracked)")
            now = dt.datetime.now()
            rows = []
            keep = {f for (sname, f, _) in SCREEN_FIELDS.values() if sname == src}
            for sym, data in fan_out(lambda s: fmp.get(endpoint, symbol=s, **params), due, src):
                if keep and isinstance(data, list):  # national TTM sources: store only the fields the screener reads
                    data = [{k: v for k, v in r.items() if k in keep} for r in data[:1]]
                rows.append({"symbol": sym, "source": src, "payload": json.dumps(data), "fetched_at": now})
                if len(rows) >= 500:
                    stats["rows"] += upsert(con, "snapshot", ["symbol", "source", "payload", "fetched_at"], rows)
                    rows = []
            stats["rows"] += upsert(con, "snapshot", ["symbol", "source", "payload", "fetched_at"], rows)


CAREERS_PER_RUN = int(os.environ.get("CAREERS_PER_RUN", "250"))


def job_careers(con, fmp=None, limit: int = CAREERS_PER_RUN) -> None:
    """Find where each healthy company posts jobs. New companies first; misses retried monthly, hits quarterly."""
    with run_job(con, None, "careers") as stats:
        rows, companies = build_screener_rows(con)
        health = jobmod.health_scores(rows)
        site = dict(con.execute("SELECT symbol, website FROM company").fetchall())
        known = {r[0]: (r[1], r[2]) for r in con.execute("SELECT symbol, ats, discovered_at FROM careers").fetchall()}
        now = dt.datetime.now()
        due = []
        # every US listing worth $1B or more, the healthy list first, then by size
        def order(r):
            h = health.get(r["s"])
            return (0 if h and jobmod.is_healthy(h, r.get("cap")) else 1, -(r.get("cap") or 0))
        for r in sorted(rows, key=order):
            if (r.get("cap") or 0) < jobmod.HEALTHY_MIN_CAP:
                continue
            k = known.get(r["s"])
            age = (now - k[1]).days if k else None
            if k is None or (k[0] == "none" and age >= 30) or age >= 90:
                due.append(r)
        due = due[:limit]
        print(f"    careers to discover: {len(due)}")
        found = []
        with ThreadPoolExecutor(6) as pool:
            for r, res in zip(due, pool.map(lambda r: jobmod.discover(r["s"], r["n"], site.get(r["s"])), due)):
                ats, board, url = res
                found.append({"symbol": r["s"], "ats": ats, "board": board, "url": url, "discovered_at": now})
        stats["rows"] = upsert(con, "careers", ["symbol", "ats", "board", "url", "discovered_at"], found)
        by = defaultdict(int)
        for f in found:
            by[f["ats"]] += 1
        print("    found:", dict(by))


EMPLOYERS_PER_RUN = int(os.environ.get("EMPLOYERS_PER_RUN", "300"))


def job_employers(con, fmp=None, limit: int = EMPLOYERS_PER_RUN) -> None:
    """Private employers named in public remote-job feeds: find their board on the public job-board APIs.
    New names first; misses are retried after 60 days, hits re-checked after 90."""
    with run_job(con, None, "employers") as stats:
        names = jobmod.feed_employers()
        public = {jobmod.norm_name(n) for (n,) in con.execute("SELECT company_name FROM company WHERE company_name IS NOT NULL").fetchall()}
        known = {r[0]: (r[1], r[2]) for r in con.execute(
            "SELECT lower(name), ats, discovered_at FROM careers WHERE symbol LIKE '@%'").fetchall()}
        now = dt.datetime.now()
        due = []
        for name, src in names.items():
            if jobmod.norm_name(name) in public:
                continue
            k = known.get(name.lower())
            age = (now - k[1]).days if k else None
            if k is None or (k[0] == "none" and age >= 60) or age >= 90:
                due.append((name, src))
        due = due[:limit]
        print(f"    employers named in feeds: {len(names)}, to check: {len(due)}")
        # logos for employers already found, refreshed from tonight's feeds
        if jobmod.FEED_LOGOS:
            con.executemany("UPDATE careers SET logo = ? WHERE symbol LIKE '@%' AND lower(name) = lower(?)",
                            [(url, name) for name, url in jobmod.FEED_LOGOS.items()])
        found = []
        with ThreadPoolExecutor(6) as pool:
            for (name, src), res in zip(due, pool.map(lambda d: jobmod.find_board(d[0]), due)):
                ats, board, url = res or ("none", None, None)
                key = f"@{board}" if board else f"@?{re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')}"
                found.append({"symbol": key, "ats": ats, "board": board, "url": url, "discovered_at": now, "name": name, "source": src})
        # one row per board: two names can lead to the same board
        found = list({f["symbol"]: f for f in found}.values())
        stats["rows"] = upsert(con, "careers", ["symbol", "ats", "board", "url", "discovered_at", "name", "source"], found)
        print(f"    boards found: {sum(1 for f in found if f['ats'] != 'none')} of {len(found)}")


def job_jobs(con, fmp=None) -> None:
    """Pull openings from the official public job-board APIs and keep data, analytics and AI roles in scope."""
    with run_job(con, None, "jobs") as stats:
        # one read per board; a public company's ticker wins over a feed's name for the same board
        boards = list({(ats, board): (sym, ats, board) for sym, ats, board in con.execute(
            "SELECT symbol, ats, board FROM careers WHERE ats IN ('greenhouse', 'lever', 'ashby', 'smartrecruiters', 'workday') "
            "ORDER BY symbol LIKE '@%' DESC").fetchall()}.values())
        matches, ok = jobmod.pull_all(boards)
        print(f"    boards answered: {ok} of {len(boards)}, matching openings: {len(matches)}")
        if boards and ok < len(boards) * 0.3:  # Workday refusals are expected some nights
            raise RuntimeError(f"only {ok} of {len(boards)} job boards answered")
        today = dt.date.today()
        first = {(a, b): c for a, b, c in con.execute("SELECT symbol, job_id, first_seen FROM job_posting").fetchall()}
        stats["rows"] = upsert(con, "job_posting",
            ["symbol", "job_id", "ats", "title", "family", "location", "where_tag", "url", "posted_at", "first_seen", "last_seen",
             "pay_min", "pay_max", "level"],
            [{**m, "first_seen": first.get((m["symbol"], m["job_id"]), today), "last_seen": today} for m in matches])
        # anything seen today that this pull no longer keeps (closed, or filtered out by the rules) drops off
        con.execute("CREATE OR REPLACE TEMP TABLE kept AS SELECT * FROM (VALUES ('', '')) t(symbol, job_id) WHERE false")
        if matches:
            con.executemany("INSERT INTO kept VALUES (?, ?)", [(m["symbol"], m["job_id"]) for m in matches])
        con.execute("DELETE FROM job_posting WHERE last_seen = ? AND (symbol, job_id) NOT IN (SELECT symbol, job_id FROM kept)",
                    [today])


MARKET_SOURCES = {
    "treasury": ("treasury-rates", lambda d: {"from": (d - dt.timedelta(days=400)).isoformat()}),
    "sectors": ("sector-performance-snapshot", lambda d: {"date": last_business_day(d + dt.timedelta(days=1)).isoformat()}),
    "earnings_calendar": ("earnings-calendar", lambda d: {"from": d.isoformat(), "to": (d + dt.timedelta(days=21)).isoformat()}),
    "dividends_calendar": ("dividends-calendar", lambda d: {"from": d.isoformat(), "to": (d + dt.timedelta(days=21)).isoformat()}),
    "gainers": ("biggest-gainers", lambda d: {}),
    "losers": ("biggest-losers", lambda d: {}),
    "actives": ("most-actives", lambda d: {}),
}


def job_market(con, fmp: FMP) -> None:
    """Market-wide series: rates, sector moves, earnings and dividend calendars, movers (about 7 calls)."""
    with run_job(con, fmp, "market") as stats:
        today = dt.date.today()
        rows = []
        for src, (endpoint, params) in MARKET_SOURCES.items():
            try:
                data = fmp.get(endpoint, **params(today))
            except PlanRestricted as e:
                print(f"    {src}: {e}")
                continue
            rows.append({"source": src, "as_of": today, "payload": json.dumps(data), "fetched_at": dt.datetime.now()})
        stats["rows"] = upsert(con, "market_snapshot", ["source", "as_of", "payload", "fetched_at"], rows)


# --------------------------------------------------------------------------- export + health


def rows_as_dicts(con, sql: str, params=None) -> list[dict]:
    cur = con.execute(sql, params or [])
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, default=str, separators=(",", ":")))


METRICS = ["revenue", "revenue_growth", "net_income", "eps_diluted", "gross_margin", "operating_margin",
           "ebitda_margin", "net_margin", "roe", "roa", "roic", "current_ratio", "quick_ratio", "cash_ratio",
           "asset_turnover", "inventory_turnover", "receivables_turnover", "debt_to_equity", "debt_to_assets",
           "interest_coverage", "net_debt_to_ebitda", "pe_ratio", "price_to_book", "price_to_sales", "ev_to_ebitda",
           "price_to_fcf", "earnings_yield", "dividend_yield", "payout_ratio", "operating_cash_flow", "capex",
           "free_cash_flow", "fcf_margin", "fcf_conversion", "fcf_yield", "buybacks", "dividends_paid", "stock_comp"]
FUND_EXPORT = "fiscal_year, " + ", ".join(METRICS)

# derived measures live in one view so pages, peers and the screener agree
METRIC_VIEW = """
CREATE OR REPLACE TEMP VIEW metric_annual AS
SELECT *,
       revenue / nullif(lag(revenue) OVER (PARTITION BY symbol ORDER BY fiscal_year), 0) - 1 AS revenue_growth,
       free_cash_flow / nullif(revenue, 0) AS fcf_margin,
       CASE WHEN net_income > 0 THEN free_cash_flow / net_income END AS fcf_conversion
FROM fundamentals_annual"""


def job_export(con) -> None:
    """Static JSON for the page: one index file plus one file per company."""
    with run_job(con, None, "export") as stats:
        con.execute(METRIC_VIEW)
        latest_sql = f"""SELECT symbol, {FUND_EXPORT} FROM metric_annual
                         QUALIFY row_number() OVER (PARTITION BY symbol ORDER BY fiscal_year DESC) = 1"""
        latest = {r["symbol"]: r for r in rows_as_dicts(con, latest_sql)}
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

        for co in index:  # latest fiscal year metrics for the screener
            m = latest.get(co["symbol"])
            co["metrics"] = {k: v for k, v in m.items() if k != "symbol" and v is not None} if m else {}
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
                LEFT JOIN ({latest_sql}) f
                       ON f.symbol = p.peer_symbol
                WHERE p.symbol = ? AND c.exchange IN ('NYSE', 'NASDAQ', 'AMEX')
                ORDER BY c.market_cap DESC NULLS LAST""", [s])
            write_json(out / "company" / f"{s}.json", {
                "profile": profile,
                "prices": [[str(d), c, v] for d, c, v in con.execute(
                    "SELECT date, close, volume FROM price_daily WHERE symbol = ? ORDER BY date", [s]).fetchall()],
                "fundamentals": rows_as_dicts(con, f"SELECT {FUND_EXPORT} FROM metric_annual "
                                                   "WHERE symbol = ? ORDER BY fiscal_year", [s]),
                "peers": peers,
                "news": rows_as_dicts(con, "SELECT published_at, title, publisher, site, url, image, summary "
                                           "FROM news WHERE symbol = ? ORDER BY published_at DESC LIMIT 25", [s]),
                # analyst, earnings, insider, dividend, segment and score snapshots, keyed by source
                "extra": {src: json.loads(payload) for src, payload in con.execute(
                    "SELECT source, payload FROM snapshot WHERE symbol = ?", [s]).fetchall()},
            })
        # drop files for companies that left the list
        keep = {f"{c['symbol']}.json" for c in index}
        for f in (out / "company").glob("*.json"):
            if f.name not in keep:
                f.unlink()
        n_screen = export_screener(con, out)
        print(f"    screener rows: {n_screen}")
        stats["rows"] = len(index)
        write_json(out / "health.json", health_report(con))


def _first(payload):
    d = json.loads(payload) if isinstance(payload, str) else payload
    return (d[0] if isinstance(d, list) and d else d) or {}


def _r(v, digits=4):
    return None if v is None or not isinstance(v, (int, float)) or v != v else round(float(v), digits)


# screener field -> (snapshot source, payload key, scale). price_change reports percents.
SCREEN_FIELDS = {
    "r1d": ("price_change", "1D", 0.01), "r1m": ("price_change", "1M", 0.01), "r3m": ("price_change", "3M", 0.01),
    "r6m": ("price_change", "6M", 0.01), "ytd": ("price_change", "ytd", 0.01), "r1y": ("price_change", "1Y", 0.01),
    "r3y": ("price_change", "3Y", 0.01), "r5y": ("price_change", "5Y", 0.01),
    "gm": ("ratios_ttm", "grossProfitMarginTTM", 1), "om": ("ratios_ttm", "operatingProfitMarginTTM", 1),
    "nm": ("ratios_ttm", "netProfitMarginTTM", 1), "cr": ("ratios_ttm", "currentRatioTTM", 1),
    "qr": ("ratios_ttm", "quickRatioTTM", 1), "de": ("ratios_ttm", "debtToEquityRatioTTM", 1),
    "ic": ("ratios_ttm", "interestCoverageRatioTTM", 1), "pe": ("ratios_ttm", "priceToEarningsRatioTTM", 1),
    "peg": ("ratios_ttm", "priceToEarningsGrowthRatioTTM", 1), "ps": ("ratios_ttm", "priceToSalesRatioTTM", 1),
    "pb": ("ratios_ttm", "priceToBookRatioTTM", 1), "pfcf": ("ratios_ttm", "priceToFreeCashFlowRatioTTM", 1),
    "dy": ("ratios_ttm", "dividendYieldTTM", 1), "pay": ("ratios_ttm", "dividendPayoutRatioTTM", 1),
    "at": ("ratios_ttm", "assetTurnoverTTM", 1),
    "roe": ("metrics_ttm", "returnOnEquityTTM", 1), "roa": ("metrics_ttm", "returnOnAssetsTTM", 1),
    "roic": ("metrics_ttm", "returnOnInvestedCapitalTTM", 1), "eve": ("metrics_ttm", "evToEBITDATTM", 1),
    "nde": ("metrics_ttm", "netDebtToEBITDATTM", 1), "fcfy": ("metrics_ttm", "freeCashFlowYieldTTM", 1),
    "ey": ("metrics_ttm", "earningsYieldTTM", 1), "iq": ("metrics_ttm", "incomeQualityTTM", 1),
    "rg": ("growth", "growthRevenue", 1), "ng": ("growth", "growthNetIncome", 1), "eg": ("growth", "growthEPS", 1),
    "pio": ("scores", "piotroskiScore", 1), "alt": ("scores", "altmanZScore", 1),
}


def build_screener_rows(con) -> tuple[list[dict], list[dict]]:
    """One compact row per US listing from profiles and snapshots. Returns (rows, company records)."""
    snaps: dict[str, dict[str, object]] = defaultdict(dict)
    for sym, src, payload in con.execute("""
            SELECT symbol, source, payload FROM snapshot
            WHERE source IN ('price_change', 'ratios_ttm', 'metrics_ttm', 'growth', 'scores', 'target', 'grades', 'earnings')""").fetchall():
        snaps[sym][src] = json.loads(payload)
    companies = rows_as_dicts(con, """
        SELECT c.symbol, c.company_name, c.state, c.city, c.sector, c.industry, c.exchange, c.market_cap, c.price,
               c.employees, c.symbol IN (SELECT symbol FROM florida_company) AS fl
        FROM universe u JOIN company c USING (symbol)
        WHERE u.last_seen >= current_date - 7 AND c.exchange IN ('NYSE', 'NASDAQ', 'AMEX') AND c.market_cap > 0""")
    today = dt.date.today().isoformat()
    rows = []
    for c in companies:
        sn = snaps.get(c["symbol"], {})
        row = {"s": c["symbol"], "n": c["company_name"], "st": c["state"], "c": c["city"], "sec": c["sector"],
               "ind": c["industry"], "cap": c["market_cap"], "px": c["price"], "emp": c["employees"]}
        if c["fl"]:
            row["fl"] = 1
        for key, (src, field, scale) in SCREEN_FIELDS.items():
            v = _first(sn.get(src, [])).get(field) if src in sn else None
            if isinstance(v, (int, float)):
                row[key] = _r(v * scale)
        tgt = _first(sn.get("target", [])).get("targetConsensus") if "target" in sn else None
        if tgt and c["price"]:
            row["tgt"] = _r(tgt, 2)
            row["up"] = _r(tgt / c["price"] - 1)
        g = _first(sn.get("grades", [])) if "grades" in sn else {}
        if g.get("consensus"):
            row["con"] = g["consensus"]
            row["nA"] = sum(int(g.get(k) or 0) for k in ("strongBuy", "buy", "hold", "sell", "strongSell"))
        er = sn.get("earnings") or []
        if isinstance(er, list) and er:
            upcoming = sorted(e["date"] for e in er if e.get("epsActual") is None and e.get("date", "") >= today)
            if upcoming:
                row["next"] = upcoming[0]
            past = [e for e in sorted(er, key=lambda e: e.get("date", ""), reverse=True)
                    if e.get("epsActual") is not None and e.get("epsEstimated")]
            if past:
                e0 = past[0]
                row["surp"] = _r((e0["epsActual"] - e0["epsEstimated"]) / abs(e0["epsEstimated"]))
                row["beats"] = sum(1 for e in past[:4] if e["epsActual"] > e["epsEstimated"])
                row["nq"] = min(4, len(past))
        rows.append({k: v for k, v in row.items() if v is not None})
    return rows, companies


def export_screener(con, out: Path) -> int:
    """National screener rows plus market-wide data. Keys are short to keep the file small."""
    rows, companies = build_screener_rows(con)
    health = jobmod.health_scores(rows)
    for r in rows:
        if r["s"] in health:
            r["hs"] = health[r["s"]]["score"]
    write_json(out / "screener.json", {"generated_at": dt.datetime.now().isoformat(timespec="seconds"), "rows": rows})

    # market-wide: latest of each source, trimmed to what the pages show
    names = {c["symbol"]: c for c in companies}
    market = {"generated_at": dt.datetime.now().isoformat(timespec="seconds")}
    for src, payload in con.execute("""
            SELECT source, arg_max(payload, as_of) FROM market_snapshot GROUP BY source""").fetchall():
        data = json.loads(payload) or []
        if src in ("earnings_calendar", "dividends_calendar", "gainers", "losers", "actives"):
            keep = []
            for e in data:
                co = names.get(e.get("symbol"))
                if not co or (co["market_cap"] or 0) < 3e8:  # US listings over $300M only
                    continue
                e = {k: v for k, v in e.items() if v is not None and k not in ("lastUpdated", "image")}
                e.update({"n": co["company_name"], "cap": co["market_cap"], "st": co["state"], "sec": co["sector"]})
                keep.append(e)
            keep.sort(key=lambda e: -(e["cap"] or 0))
            data = keep[:400]
        elif src == "treasury":
            data = sorted(data, key=lambda r: r["date"])
        market[src] = data
    write_json(out / "market.json", market)
    export_jobs(con, out, rows, health)
    return len(rows)


# metrics each company is compared on against its industry: (key, higher is better)
PEER_METRICS = [("gm", 1), ("om", 1), ("nm", 1), ("roic", 1), ("roe", 1), ("rg", 1), ("eg", 1), ("fcfy", 1),
                ("cr", 1), ("de", -1), ("ic", 1), ("nde", -1), ("alt", 1), ("pio", 1), ("pe", -1), ("r1y", 1)]
# the short list behind the one-number industry standing on /jobs/
STANDING = [("om", 1), ("roic", 1), ("rg", 1), ("fcfy", 1), ("de", -1), ("pio", 1)]
PEER_MIN = 8  # an industry thinner than this is compared at the sector level


def _quantile(vals: list[float], q: float) -> float:
    i = (len(vals) - 1) * q
    lo, hi = int(i), min(int(i) + 1, len(vals) - 1)
    return vals[lo] + (vals[hi] - vals[lo]) * (i - lo)


def export_jobs(con, out: Path, rows: list[dict], health: dict) -> None:
    """jobs.json: matching openings, and every company that has one or makes the healthy list, with its industry standing.
    Private employers carry no financials. jobs-co/<SYMBOL>.json: one public company's profile, ratios, standing on each
    ratio within its industry, and largest competitors."""
    careers = {r["symbol"]: r for r in rows_as_dicts(con, "SELECT * FROM careers")}
    postings = rows_as_dicts(con, """
        SELECT symbol, title, family, level, location, where_tag, url, posted_at, first_seen, pay_min, pay_max
        FROM job_posting WHERE last_seen >= current_date - 1 ORDER BY first_seen DESC, posted_at DESC""")
    families = {f for f, _ in jobmod.FAMILIES}
    postings = [j for j in postings if j["family"] in families]  # rows from retired role families age out
    # a private entry whose board belongs to a public company is that company: keep the public one
    public_boards = {(c["ats"], c["board"]) for k, c in careers.items() if not k.startswith("@") and c.get("board")}
    dupes = {k for k, c in careers.items() if k.startswith("@") and (c.get("ats"), c.get("board")) in public_boards}
    # and a private entry named like a listed company is credited to that company's ticker
    by_name = {}
    for r in sorted(rows, key=lambda r: -(r.get("cap") or 0)):
        by_name.setdefault(jobmod.norm_name(r["n"]), r["s"])
    alias = {k: by_name[jobmod.norm_name(c.get("name") or "")] for k, c in careers.items()
             if k.startswith("@") and k not in dupes and jobmod.norm_name(c.get("name") or "") in by_name}
    for j in postings:
        j["symbol"] = alias.get(j["symbol"], j["symbol"])
    postings = [j for j in postings if j["symbol"] not in dupes and jobmod.family_of(j["title"])]
    per = defaultdict(int)
    for j in postings:
        per[j["symbol"]] += 1

    # peer groups: every US listing in the same industry, or the sector when the industry is thin
    real = [r for r in rows if r.get("ind") != "Shell Companies" and r.get("om") is not None]
    by_ind, by_sec = defaultdict(list), defaultdict(list)
    for r in real:
        by_ind[r.get("ind")].append(r)
        by_sec[r.get("sec")].append(r)

    def group_of(r):
        g = by_ind.get(r.get("ind"), [])
        return ("industry", r.get("ind"), g) if len(g) >= PEER_MIN else ("sector", r.get("sec"), by_sec.get(r.get("sec"), []))

    sorted_cache: dict[tuple, list[float]] = {}

    def dist(kind, name, members, key):
        k = (kind, name, key)
        if k not in sorted_cache:
            sorted_cache[k] = sorted(m[key] for m in members if isinstance(m.get(key), (int, float)))
        return sorted_cache[k]

    def pct_in(vals, v, direction):
        """share of the group this company beats on this metric, 0 to 100"""
        if not vals:
            return None
        below = sum(1 for x in vals if x < v) + 0.5 * sum(1 for x in vals if x == v)
        p = below / len(vals) * 100
        return round(p if direction > 0 else 100 - p)

    companies, details = [], {}
    for r in rows:
        h = health.get(r["s"])
        strong = bool(h and jobmod.is_healthy(h, r.get("cap")))
        if not strong and not per[r["s"]]:
            continue
        c = careers.get(r["s"], {})
        kind, gname, members = group_of(r)
        cmp, standing = {}, []
        for key, d in PEER_METRICS:
            v = r.get(key)
            vals = dist(kind, gname, members, key)
            if not isinstance(v, (int, float)) or len(vals) < 5:
                continue
            p = pct_in(vals, v, d)
            cmp[key] = {"v": v, "p": p, "n": len(vals), "q": [_r(_quantile(vals, q), 4) for q in (0.1, 0.25, 0.5, 0.75, 0.9)]}
            if (key, d) in STANDING:
                standing.append(p)
        companies.append({
            "s": r["s"], "n": r["n"], "c": r.get("c"), "st": r.get("st"), "sec": r.get("sec"), "ind": r.get("ind"),
            "cap": r.get("cap"), "emp": r.get("emp"), "score": h["score"] if h else None, "kind": "strong" if strong else "public",
            "flags": (h or {}).get("flags") or [],
            "ir": round(sum(standing) / len(standing)) if len(standing) >= 3 else None,
            "ig": gname, "ik": kind, "in": len(members),
            "ats": c.get("ats"), "careers": c.get("url"), "jobs": per[r["s"]],
        })
        peers = sorted((m for m in members if m["s"] != r["s"]), key=lambda m: -(m.get("cap") or 0))[:8]
        details[r["s"]] = {"cmp": cmp, "pillars": (h or {}).get("pillars") or {}, "peers": peers}
    companies.sort(key=lambda c: -(c["score"] or 0))
    healthy = {c["s"]: c for c in companies}  # every public company with a page
    strong_set = {c["s"] for c in companies if c["kind"] == "strong"}
    # private employers with openings
    for key, n in per.items():
        if key.startswith("@") and key in careers:
            c = careers[key]
            companies.append({"s": key, "n": c.get("name") or key[1:], "kind": "private", "src": c.get("source"), "img": c.get("logo"),
                              "ats": c.get("ats"), "careers": c.get("url"), "jobs": n, "flags": []})
    allco = {c["s"] for c in companies}

    profiles = {p["symbol"]: p for p in rows_as_dicts(con, f"""
        SELECT symbol, ceo, website, description, ipo_date, image, exchange, address, zip
        FROM company WHERE symbol IN ({",".join("?" * len(healthy)) or "NULL"})""", list(healthy))}
    for c in companies:
        prof = profiles.get(c["s"]) or {}
        if prof.get("image"):
            c["img"] = prof["image"]
        # the company's web domain: the page shows its site icon first, which reads on a light tile
        host = re.sub(r"^https?://", "", str(prof.get("website") or "")).split("/")[0].lower()
        if host.startswith("www."):
            host = host[4:]
        if "." in host:
            c["dom"] = host
    by_row = {r["s"]: r for r in rows}
    co_dir = out / "jobs-co"
    if co_dir.exists():  # companies that left the list lose their file
        for f in co_dir.glob("*.json"):
            f.unlink()
    peer_keys = ("cap", "rg", "gm", "om", "nm", "roic", "de", "fcfy", "pe", "r1y")
    for sym, det in details.items():
        p, r = profiles.get(sym, {}), by_row[sym]
        write_json(co_dir / f"{sym}.json", {
            "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
            "p": {"ceo": p.get("ceo"), "web": p.get("website"), "desc": p.get("description"),
                  "ipo": str(p.get("ipo_date") or "") or None, "img": p.get("image"), "ex": p.get("exchange"),
                  "addr": ", ".join(x for x in (p.get("address"), r.get("c"), r.get("st"), p.get("zip")) if x) or None},
            "fin": {k: r[k] for k in ("px", "pio") if r.get(k) is not None},
            "pillars": det["pillars"], "cmp": det["cmp"],
            "peers": [{"s": m["s"], "n": m["n"], "st": m.get("st"), "hs": health.get(m["s"], {}).get("score"),
                       "ok": m["s"] in healthy, "strong": m["s"] in strong_set, "jobs": healthy[m["s"]]["jobs"] if m["s"] in healthy else 0,
                       **{k: m[k] for k in peer_keys if m.get(k) is not None}} for m in det["peers"]],
        })

    # one role posted once per city shows once, with every city and the most workable location tag
    reach = {"remote": 0, "jacksonville": 1, "florida": 2, "us": 3, "international": 4}
    merged: dict[tuple, dict] = {}
    for j in postings:
        if j["symbol"] not in allco:
            continue
        k = (j["symbol"], j["title"].strip().lower())
        m = merged.get(k)
        if m is None:
            merged[k] = {"s": j["symbol"], "t": j["title"].strip(), "f": j["family"], "lv": j["level"] or "Mid",
                         "locs": [j["location"]], "w": j["where_tag"],
                         "u": j["url"], "p": str(j["posted_at"] or ""), "fs": str(j["first_seen"] or ""),
                         "lo": j["pay_min"], "hi": j["pay_max"]}
            continue
        if j["location"] and j["location"] not in m["locs"]:
            m["locs"].append(j["location"])
        if reach.get(j["where_tag"], 9) < reach.get(m["w"], 9):
            m["w"], m["u"] = j["where_tag"], j["url"]
        m["p"] = max(m["p"], str(j["posted_at"] or ""))
        if j["pay_min"] and (not m["lo"] or j["pay_max"] > m["hi"]):
            m["lo"], m["hi"] = j["pay_min"], j["pay_max"]
    jobs = []
    for m in merged.values():
        locs = [l for l in m.pop("locs") if l]
        m["loc"] = "; ".join(locs[:3]) + (f" and {len(locs) - 3} more" if len(locs) > 3 else "")
        if not m["lo"]:
            m.pop("lo"), m.pop("hi")
        jobs.append(m)
    for c in companies:
        c["jobs"] = sum(1 for j in jobs if j["s"] == c["s"])
    write_json(out / "jobs.json", {
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "rules": {"score": jobmod.HEALTHY_SCORE, "min_cap": jobmod.HEALTHY_MIN_CAP},
        "scored": len(health),
        "companies": companies, "jobs": jobs,
    })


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
                                                "peers", "news", "snapshots", "market", "careers", "employers", "jobs", "export",
                                                "health", "status"])
    ap.add_argument("--budget", type=int, default=SNAPSHOT_BUDGET, help="snapshot call budget for this run")
    ap.add_argument("--only", default="", help="comma-separated snapshot sources to refresh (default: all)")
    args = ap.parse_args()
    sys.stdout.reconfigure(line_buffering=True)  # live progress in CI logs and redirected runs

    con = connect()
    needs_api = set(args.jobs) - {"export", "health", "status", "careers", "employers", "jobs"}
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
            job_market(con, fmp)
            job_snapshots(con, fmp, budget=args.budget)
            job_careers(con)
            job_employers(con)
            job_jobs(con)
            job_export(con)
            ok = job_health(con)
        elif job in ("careers", "employers", "jobs"):
            globals()[f"job_{job}"](con)
            ok = True
        elif job in ("export", "health", "status"):
            ok = {"export": lambda: job_export(con) or True, "health": lambda: job_health(con),
                  "status": lambda: job_status(con) or True}[job]()
        elif job == "snapshots":
            job_snapshots(con, fmp, budget=args.budget, only=[s for s in args.only.split(",") if s] or None)
            ok = True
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

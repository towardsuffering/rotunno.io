"""Financial health score for every US listing: percentiles on profitability, cash generation,
balance sheet and growth, with a minimum score and market value for the "financially strong" list."""
from __future__ import annotations

from collections import defaultdict

FINANCIAL = {"Financial Services", "Real Estate"}

# ----------------------------------------------------------------------------- health score

# pillar -> [(field, direction)]; fields are screener.json keys built in ingest.export_screener
PILLARS = {
    "Profitability": [("roic", 1), ("om", 1)],
    "Cash generation": [("iq", 1), ("fcfy", 1)],
    "Balance sheet": [("ic", 1), ("nde", -1), ("cr", 1), ("alt", 1)],
    "Growth": [("rg", 1), ("eg", 1)],
}
# banks, insurers and REITs: cash flow and leverage ratios don't describe them, so lean on returns and growth
FIN_PILLARS = {
    "Profitability": [("roe", 1), ("nm", 1)],
    "Growth": [("rg", 1), ("eg", 1)],
}


def _pct_rank(values: list[float]) -> dict[float, float]:
    s = sorted(values)
    n = len(s)
    out = {}
    for i, v in enumerate(s):
        out.setdefault(v, (i + 0.5) / n * 100)
    return out


def health_scores(rows: list[dict]) -> dict[str, dict]:
    """rows: screener rows (symbol 's', sector 'sec', metric fields). Returns symbol -> score breakdown."""
    by_sector = defaultdict(list)
    for r in rows:
        by_sector[r.get("sec") or "Other"].append(r)
    ranks: dict[tuple[str, str], dict[float, float]] = {}
    fields = {f for p in (*PILLARS.values(), *FIN_PILLARS.values()) for f, _ in p}
    for sec, members in by_sector.items():
        pool = members if len(members) >= 15 else rows  # thin sectors rank against the whole market
        for f in fields:
            vals = [r[f] for r in pool if isinstance(r.get(f), (int, float))]
            if f == "nde":  # net debt below zero is net cash: best possible
                vals = [v for v in vals]
            ranks[(sec, f)] = _pct_rank(vals) if len(vals) >= 5 else {}

    def pct(r, f, direction):
        v = r.get(f)
        table = ranks.get((r.get("sec") or "Other", f), {})
        if not isinstance(v, (int, float)) or not table:
            return None
        p = table.get(v)
        if p is None:  # value came from the market-wide pool
            keys = sorted(table)
            p = sum(1 for k in keys if k <= v) / len(keys) * 100
        return p if direction > 0 else 100 - p

    out = {}
    for r in rows:
        fin = r.get("sec") in FINANCIAL
        pillars = {}
        for name, items in (FIN_PILLARS if fin else PILLARS).items():
            vals = [x for x in (pct(r, f, d) for f, d in items) if x is not None]
            if vals:
                pillars[name] = round(sum(vals) / len(vals), 1)
        if isinstance(r.get("pio"), (int, float)):
            pillars["Piotroski"] = round(r["pio"] / 9 * 100, 1)
        if len(pillars) < 3:
            continue
        score = round(sum(pillars.values()) / len(pillars), 1)
        flags = []
        if isinstance(r.get("pio"), (int, float)) and r["pio"] <= 3:
            flags.append("Piotroski score of 3 or less")
        if isinstance(r.get("nm"), (int, float)) and r["nm"] < 0:
            flags.append("Losing money over the last 12 months")
        if isinstance(r.get("rg"), (int, float)) and r["rg"] < -0.1:
            flags.append("Revenue down more than 10%")
        if not fin and isinstance(r.get("ic"), (int, float)) and 0 <= r["ic"] < 1.5:
            flags.append("Interest coverage under 1.5x")
        if not fin and isinstance(r.get("alt"), (int, float)) and r["alt"] < 1.8:
            flags.append("Altman Z-score in the distress zone")
        out[r["s"]] = {"score": score, "pillars": pillars, "flags": flags}
    return out


HEALTHY_SCORE = 65
HEALTHY_MIN_CAP = 1e9


def is_healthy(h: dict, cap: float) -> bool:
    return h["score"] >= HEALTHY_SCORE and not h["flags"] and (cap or 0) >= HEALTHY_MIN_CAP


# ----------------------------------------------------------------------------- careers discovery

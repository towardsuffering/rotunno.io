"""Job screener: financial health score, careers discovery and job pulls.

Health score: for every US company, five pillars scored as percentiles within its sector, then averaged.
Careers: for US public companies (healthiest first), find the hiring system from the company website, or by checking
the public job-board APIs that Greenhouse, Lever, Ashby and SmartRecruiters publish for exactly this purpose.
Employers: private companies named in public remote-job feeds (Remotive, Himalayas, Jobicy, Remote OK) are checked
against those same job-board APIs; the feeds only supply names, and every listed opening comes from the employer's own board.
Jobs: pull openings from those boards, and from Workday careers sites through the same JSON search the site itself uses,
paced slowly. iCIMS, Oracle and other systems get a link to the company's own job search instead.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import re
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

import requests

UA = {"User-Agent": "rotunno-job-screener/1.0 (+https://rotunno.ai/jobs/)"}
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

PAT = {
    "workday": re.compile(r"https?://([a-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([A-Za-z0-9_-]+)"),
    "greenhouse": re.compile(r"(?:boards|job-boards)(?:-api)?\.greenhouse\.io/(?:v1/boards/|embed/job_board(?:/js)?\?for=)?([a-z0-9]+)"),
    "lever": re.compile(r"jobs\.lever\.co/([a-z0-9-]+)"),
    "ashby": re.compile(r"jobs\.ashbyhq\.com/([A-Za-z0-9.-]+)"),
    "smartrecruiters": re.compile(r"(?:jobs|careers)\.smartrecruiters\.com/([A-Za-z0-9]+)"),
    "icims": re.compile(r"https?://([a-z0-9-]+)\.icims\.com"),
    "oracle": re.compile(r"https?://([a-z0-9-]+\.fa\.[a-z0-9-]+\.oraclecloud\.com)[^\"'\s]*"),
}
SKIP = {"workday": {"www", "wday"}, "greenhouse": {"embed", "v1", "js"}, "icims": {"www", "careers"}}


def _match(text: str):
    for ats, p in PAT.items():
        for m in p.finditer(text):
            if m.group(1).lower() in SKIP.get(ats, set()):
                continue
            return ats, m
    return None


def _board(ats: str, m: re.Match) -> tuple[str, str]:
    """(board id, url a person should open)"""
    if ats == "workday":
        host, site = f"{m.group(1)}.{m.group(2)}.myworkdayjobs.com", m.group(3)
        return f"{host}/{m.group(1)}/{site}", f"https://{host}/{site}?q=data"
    if ats == "greenhouse":
        return m.group(1), f"https://job-boards.greenhouse.io/{m.group(1)}"
    if ats == "lever":
        return m.group(1), f"https://jobs.lever.co/{m.group(1)}"
    if ats == "ashby":
        return m.group(1), f"https://jobs.ashbyhq.com/{m.group(1)}"
    if ats == "smartrecruiters":
        return m.group(1), f"https://jobs.smartrecruiters.com/{m.group(1)}"
    if ats == "icims":
        return m.group(1), f"https://{m.group(1)}.icims.com/jobs/search?ss=1&searchKeyword=data"
    return m.group(1), m.group(0)


def _get(url: str, **kw):
    try:
        return requests.get(url, headers=UA, timeout=12, allow_redirects=True, **kw)
    except requests.RequestException:
        return None


def _slugs(name: str, website: str | None, symbol: str) -> list[str]:
    stem = re.sub(r"^https?://(www\.)?", "", website or "").split("/")[0].split(".")[0]
    clean = re.sub(r"[,.]|\b(inc|corp|corporation|company|co|holdings|group|ltd|plc|the|class [a-z])\b", " ", (name or "").lower())
    words = [w for w in re.split(r"[^a-z0-9]+", clean) if w]
    cands = [stem, "".join(words), words[0] if words else "", "-".join(words), symbol.lower()]
    seen, out = set(), []
    for c in cands:
        if c and len(c) > 2 and c not in seen:
            seen.add(c)
            out.append(c)
    return out


def _api_board(slug: str):
    """Check the official public job-board APIs for a board under this name."""
    r = _get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs")
    if r is not None and r.ok and r.json().get("jobs"):
        return "greenhouse", slug, f"https://job-boards.greenhouse.io/{slug}"
    r = _get(f"https://api.lever.co/v0/postings/{slug}?mode=json&limit=1")
    if r is not None and r.ok and isinstance(r.json(), list) and r.json():
        return "lever", slug, f"https://jobs.lever.co/{slug}"
    r = _get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}")
    if r is not None and r.ok and r.json().get("jobs"):
        return "ashby", slug, f"https://jobs.ashbyhq.com/{slug}"
    r = _get(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=1")
    if r is not None and r.ok and r.json().get("totalFound"):
        return "smartrecruiters", slug, f"https://jobs.smartrecruiters.com/{slug}"
    return None


def discover(symbol: str, name: str, website: str | None):
    """Return (ats, board, url). Website first, then the public job-board APIs by name."""
    if website:
        site = website.rstrip("/")
        dom = re.sub(r"^https?://(www\.)?", "", site).split("/")[0]
        for url in (f"{site}/careers", f"https://careers.{dom}", f"https://jobs.{dom}", f"{site}/jobs", site):
            r = _get(url)
            if r is None:
                continue
            hit = _match(r.url) or (_match(r.text) if r.ok else None)
            if hit:
                board, link = _board(*hit)
                return hit[0], board, link
    for slug in _slugs(name, website, symbol):
        found = _api_board(slug)
        if found:
            return found
    fallback = f"{website.rstrip('/')}/careers" if website else None
    return "none", None, fallback


# ----------------------------------------------------------------------------- job pulls (official public APIs only)

# the roles this search is for: analyst and BI work, and enablement, training and program coordination
FAMILIES = [
    ("Enablement and training", re.compile(
        r"enablement|\btrainer\b|training (specialist|manager|coordinator|lead|consultant|facilitator|developer|partner|analyst|program)|"
        r"\bsales training\b|learning (and|&) development|\bl&d\b|\blearning (specialist|manager|consultant|partner|experience|program)|"
        r"instructional design|curriculum|onboarding (specialist|manager|coordinator|lead|program)|program coordinator|"
        r"readiness|\bfacilitator\b|sales coach|performance coach|\bcoach\b.*\b(sales|team|agent)", re.I)),
    ("Analyst and BI", re.compile(
        r"(data|business|bi|reporting|insights?|operations|ops|revenue|sales|marketing|product|pricing|strategy|performance|"
        r"commercial|customer|workforce|planning|growth|people|hr|program|process|quality|systems) analyst|"
        r"\banalyst\b.*\b(data|analytics|reporting|insights|operations)\b|business intelligence|\bbi (manager|lead|specialist)|"
        r"analytics (manager|lead|specialist|consultant|analyst|associate|partner|coordinator)|"
        r"(revenue|sales|business|marketing|go[- ]to[- ]market|gtm) operations (specialist|manager|lead|associate|coordinator|analyst)|"
        r"\b(rev ?ops|sales ?ops)\b|reporting (specialist|manager|lead)|insights (manager|lead|specialist)|data quality|"
        r"data visuali[sz]ation|tableau|power bi|\b(director|manager)\b.*\banalytics\b", re.I)),
]
# out of scope: engineering and science titles, clinical and trades work, internships, executive and agency roles
EXCLUDE = re.compile(r"engineer|developer|scientist|architect|\bintern\b|internship|co-op|apprentice|attorney|counsel|paralegal|"
                     r"nurse|\brn\b|clinical|physician|pharmac|therap|medical|teacher|tutor|driver|technician|mechanic|warehouse|"
                     r"\bvp\b|vice president|chief|\bhead of\b|\bsvp\b|\bevp\b|security|cyber|\bsoc\b|threat|fraud investigator|"
                     r"credit analyst|quantitative|\bquant\b|underwrit|actuar|investment banking|equity research|trader|lifeguard|fitness|personal trainer|"
                     r"athletic|dog trainer|animal|flight|pilot|aviation|safety trainer|cdl|forklift", re.I)
LEVELS = [
    ("Manager", re.compile(r"\b(director|manager|mgr)\b", re.I)),
    ("Senior or lead", re.compile(r"\b(senior|sr\.?|lead|principal|staff|iii|iv)\b", re.I)),
    ("Entry", re.compile(r"\b(junior|jr\.?|associate|entry|assistant|coordinator|i)\b", re.I)),
]


def level_of(title: str) -> str:
    for name, pat in LEVELS:
        if pat.search(title or ""):
            return name
    return "Mid"


JAX = re.compile(r"jacksonville|st\.? augustine|saint augustine|ponte vedra|orange park|fleming island|fernandina|nocatee|st\.? johns|atlantic beach|neptune beach|yulee|green cove", re.I)
REMOTE = re.compile(r"remote|anywhere|virtual|work from home|distributed|home[- ]based", re.I)
ABROAD = re.compile(r"canada|ontario|british columbia|quebec|alberta|toronto|vancouver|montreal|ottawa|calgary|"
                    r"united kingdom|\buk\b|england|scotland|wales|london|manchester|edinburgh|belfast|"
                    r"india|bangalore|bengaluru|hyderabad|gurugram|gurgaon|noida|pune|chennai|mumbai|delhi|"
                    r"europe|emea|apac|latam|mexico|guadalajara|brazil|s[aã]o paulo|germany|berlin|munich|stuttgart|"
                    r"frankfurt|hamburg|france|paris|ireland|dublin|cork|poland|warsaw|krak[oó]w|wroc[lł]aw|spain|"
                    r"madrid|barcelona|netherlands|amsterdam|belgium|brussels|switzerland|zurich|geneva|austria|vienna|"
                    r"sweden|stockholm|denmark|copenhagen|norway|oslo|finland|helsinki|italy|milan|rome|czech|prague|"
                    r"hungary|budapest|latvia|riga|lithuania|vilnius|estonia|tallinn|ukraine|kyiv|serbia|belgrade|"
                    r"bulgaria|sofia|greece|athens|turkey|istanbul|uae|dubai|abu dhabi|saudi|riyadh|egypt|cairo|"
                    r"south africa|cape town|johannesburg|nigeria|lagos|kenya|nairobi|singapore|australia|sydney|"
                    r"melbourne, (vic|australia)|new zealand|auckland|japan|tokyo|korea|seoul|china|shanghai|beijing|"
                    r"shenzhen|guangdong|hong kong|taiwan|taipei|philippines|manila|malaysia|kuala lumpur|penang|"
                    r"thailand|bangkok|vietnam|ho chi minh|hanoi|indonesia|jakarta|israel|tel aviv|argentina|"
                    r"buenos aires|colombia|bogot[aá]|medell[ií]n|chile|santiago|peru|lima|costa rica|portugal|lisbon|"
                    r"romania|bucharest|cluj|uruguay|montevideo|puerto rico", re.I)
US_STATES = ("alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|florida|georgia|hawaii|idaho|"
             "illinois|indiana|iowa|kansas|kentucky|louisiana|maine|maryland|massachusetts|michigan|minnesota|"
             "mississippi|missouri|montana|nebraska|nevada|new hampshire|new jersey|new mexico|new york|"
             "north carolina|north dakota|ohio|oklahoma|oregon|pennsylvania|rhode island|south carolina|south dakota|"
             "tennessee|texas|utah|vermont|virginia|washington|west virginia|wisconsin|wyoming|district of columbia")
US_CODES = ("AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|"
            "OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC")
US_MARK = re.compile(rf"united states|\busa\b|\bu\.s\.|\bus\b|\b({US_STATES})\b|(?-i:,\s*({US_CODES})\b)|"
                     r"\b(new york city|nyc|san francisco|bay area|seattle|boston|chicago|austin|dallas|houston|"
                     r"atlanta|denver|los angeles|san diego|san jose|sunnyvale|mountain view|palo alto|menlo park|"
                     r"santa clara|cupertino|redwood city|oakland|irvine|portland|phoenix|salt lake city|minneapolis|"
                     r"detroit|pittsburgh|philadelphia|charlotte|raleigh|durham|nashville|columbus|cincinnati|"
                     r"cleveland|st\.? louis|kansas city|indianapolis|milwaukee|baltimore|arlington|reston|mclean|"
                     r"herndon|richmond|las vegas|boise|madison|ann arbor|princeton|stamford|hartford|cambridge, ma)\b",
                     re.I)
US_COUNTRY = {"us", "usa", "united states", "united states of america"}


def family_of(title: str):
    if EXCLUDE.search(title):
        return None
    for fam, pat in FAMILIES:
        if pat.search(title):
            return fam
    return None


FLORIDA = re.compile(r"florida|,\s*fl\b|\bfl,|miami|tampa|orlando|fort lauderdale|ft\.? lauderdale|boca raton|st\.? petersburg|"
                     r"west palm|tallahassee|sarasota|naples|gainesville|clearwater|lakeland|pensacola|melbourne|daytona|"
                     r"fort myers|plantation|sunrise|doral|coral gables|weston|maitland|lake mary|riverview", re.I)


def is_remote(location: str, remote_flag: bool = False) -> bool:
    return bool(remote_flag or REMOTE.search(location or ""))


def where_of(location: str, remote_flag: bool = False, country: str | None = None) -> str:
    """Most specific place first: jacksonville, florida, remote (US), us, international.

    A posting is US when the job board's own country field says so, or when any of its listed locations
    is clearly in the US. A bare city the lists don't recognize counts as international, unless the role is remote.
    """
    loc = location or ""
    segs = [s for s in re.split(r"[;|]", loc) if s.strip()]
    text_us = any(not ABROAD.search(s) and (US_MARK.search(s) or FLORIDA.search(s) or JAX.search(s)) for s in segs)
    text_abroad = any(ABROAD.search(s) for s in segs)
    remote = is_remote(loc, remote_flag)
    if country:
        us = country.strip().lower() in US_COUNTRY or text_us
    else:
        us = text_us or (remote and not text_abroad)
    if not us:
        return "international"
    if JAX.search(loc):
        return "jacksonville"
    if FLORIDA.search(loc) and not ABROAD.search(loc):
        return "florida"
    return "remote" if remote else "us"


USD_TEXT = re.compile(r"\bUSD\b|US\s?\$|U\.S\.\s?dollars|US dollars|United States dollars", re.I)


def pays_usd(ats: str, board: str, job: dict) -> bool:
    """True only when the posting states pay in US dollars: the board's pay fields first, then the description."""
    raw = job.get("_raw") or {}
    if ats == "ashby":
        comp = raw.get("compensation") or {}
        codes = {c.get("currencyCode") for c in comp.get("summaryComponents") or [] if c.get("currencyCode")}
        if codes:
            return "USD" in codes
    elif ats == "lever":
        cur = (raw.get("salaryRange") or {}).get("currency")
        if cur:
            return cur.upper() == "USD"
    elif ats == "greenhouse":
        r = _get(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{job['job_id']}?pay_transparency=true")
        d = r.json() if r is not None and r.ok else {}
        codes = {p.get("currency_type") for p in d.get("pay_input_ranges") or [] if p.get("currency_type")}
        if codes:
            return "USD" in codes
    return bool(USD_TEXT.search(job.get("_desc") or ""))


def description_text(ats: str, board: str, job: dict) -> str:
    """Plain text of the posting. Greenhouse, Lever and Ashby send it with the list; SmartRecruiters needs one call."""
    raw = job.get("_raw") or {}
    if ats == "ashby":
        return raw.get("descriptionPlain") or ""
    if ats == "lever":
        return " ".join(str(raw.get(k) or "") for k in ("openingPlain", "descriptionPlain", "additionalPlain"))
    if ats == "greenhouse":
        body = html.unescape(raw.get("content") or "")
    elif ats == "smartrecruiters":
        r = _get(f"https://api.smartrecruiters.com/v1/companies/{board}/postings/{job['job_id']}")
        d = r.json() if r is not None and r.ok else {}
        body = " ".join(str((sec or {}).get("text") or "") for sec in (((d.get("jobAd") or {}).get("sections")) or {}).values())
    else:
        return ""
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", body))


# ----------------------------------------------------------------------------- pay

# "$150,000 - $200,000", "$150K to $200K", "$150k–$200k"; annual figures only (hourly ranges fall under the floor)
_AMT = r"\$\s?(\d{2,3}(?:,\d{3})+(?:\.\d{2})?|\d{2,3}(?:\.\d)?\s?[kK])"
PAY_RANGE = re.compile(_AMT + r"\s*(?:USD)?\s*(?:-|\u2013|\u2014|to)\s*" + _AMT.replace("\\$\\s?", "\\$?\\s?"))


def _amount(s: str) -> float:
    s = s.replace(",", "").strip()
    return float(s[:-1]) * 1000 if s[-1] in "kK" else float(s)


def pay_of(ats: str, job: dict, text: str) -> tuple[int | None, int | None]:
    """Annual base pay in USD as (low, high), from the board's pay fields first, then the posting text."""
    raw = job.get("_raw") or {}
    if ats == "ashby":
        for c in (raw.get("compensation") or {}).get("summaryComponents") or []:
            if c.get("compensationType") == "Salary" and c.get("currencyCode") == "USD" and c.get("interval") == "1 YEAR" and c.get("minValue"):
                return int(c["minValue"]), int(c.get("maxValue") or c["minValue"])
    if ats == "lever":
        sr = raw.get("salaryRange") or {}
        if (sr.get("currency") or "").upper() == "USD" and sr.get("interval") == "per-year-salary" and sr.get("min"):
            return int(sr["min"]), int(sr.get("max") or sr["min"])
    lows, highs = [], []
    for m in PAY_RANGE.finditer(text or ""):
        lo, hi = _amount(m.group(1)), _amount(m.group(2))
        if 30_000 <= lo <= hi <= 1_500_000:
            lows.append(lo)
            highs.append(hi)
        if len(lows) >= 6:
            break
    # postings that list a range per pay zone: report the full span
    return (int(min(lows)), int(max(highs))) if lows else (None, None)


def _norm_date(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):  # epoch ms
        return dt.datetime.fromtimestamp(v / 1000, dt.UTC).date().isoformat()
    return str(v)[:10]


def fetch_jobs(ats: str, board: str) -> list[dict]:
    """Normalized postings: job_id, title, location, remote, country (when the board gives one), url, posted_at, _raw."""
    out = []
    if ats == "greenhouse":
        r = _get(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true")
        for j in (r.json().get("jobs", []) if r is not None and r.ok else []):
            out.append({"job_id": str(j["id"]), "title": j.get("title", ""), "location": (j.get("location") or {}).get("name", ""),
                        "remote": False, "country": None, "url": j.get("absolute_url"),
                        "posted_at": _norm_date(j.get("updated_at")), "_raw": j})
    elif ats == "lever":
        r = _get(f"https://api.lever.co/v0/postings/{board}?mode=json")
        for j in (r.json() if r is not None and r.ok else []):
            cats = j.get("categories") or {}
            locs = cats.get("allLocations") or [cats.get("location") or ""]
            out.append({"job_id": j["id"], "title": j.get("text", ""), "location": "; ".join(l for l in locs if l),
                        "remote": (j.get("workplaceType") == "remote"), "country": j.get("country"), "url": j.get("hostedUrl"),
                        "posted_at": _norm_date(j.get("createdAt")), "_raw": j})
    elif ats == "ashby":
        r = _get(f"https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=true")
        for j in (r.json().get("jobs", []) if r is not None and r.ok else []):
            if j.get("isListed") is False:
                continue
            secondary = [s.get("location", "") for s in j.get("secondaryLocations") or []]
            out.append({"job_id": j.get("id") or j.get("jobUrl"), "title": j.get("title", ""),
                        "location": "; ".join([j.get("location") or "", *secondary]).strip("; "),
                        "remote": bool(j.get("isRemote")) or j.get("workplaceType") == "Remote",
                        "country": ((j.get("address") or {}).get("postalAddress") or {}).get("addressCountry"),
                        "url": j.get("jobUrl"), "posted_at": _norm_date(j.get("publishedAt")), "_raw": j})
    elif ats == "smartrecruiters":
        offset = 0
        while offset < 1000:
            r = _get(f"https://api.smartrecruiters.com/v1/companies/{board}/postings?limit=100&offset={offset}")
            data = r.json() if r is not None and r.ok else {}
            for j in data.get("content", []):
                loc = j.get("location") or {}
                out.append({"job_id": j["id"], "title": j.get("name", ""),
                            "location": ", ".join(x for x in (loc.get("city"), loc.get("region"), loc.get("country")) if x),
                            "remote": bool(loc.get("remote")), "country": loc.get("country"),
                            "url": f"https://jobs.smartrecruiters.com/{board}/{j['id']}", "posted_at": _norm_date(j.get("releasedDate"))})
            offset += 100
            if offset >= data.get("totalFound", 0):
                break
    return out


# ----------------------------------------------------------------------------- Workday

# Workday careers sites search through a JSON endpoint; it throttles hard, so each cluster is read one request at a
# time with a pause, a few searches per company, and a cluster that keeps refusing is left for the next night
WD_QUERIES = ["analyst", "enablement", "training", "analytics"]
WD_GAP = 3.0
WD_DETAILS = 8  # detail reads per board, newest postings first
WD_HDR = {**UA, "Content-Type": "application/json", "Accept": "application/json"}


def _wd_date(posted: str, today: dt.date) -> str | None:
    t = (posted or "").lower()
    if "today" in t:
        return today.isoformat()
    if "yesterday" in t:
        return (today - dt.timedelta(days=1)).isoformat()
    m = re.search(r"(\d+)\+? days? ago", t)
    return (today - dt.timedelta(days=int(m.group(1)))).isoformat() if m else None


def fetch_workday_cluster(boards: list[tuple[str, str]], gap: float = WD_GAP) -> tuple[list[dict], int]:
    """boards: (symbol, 'host/tenant/site') on one Workday cluster. Returns postings whose titles match, and boards read."""
    out, ok, refused = [], 0, 0
    today = dt.date.today()
    for sym, board in boards:
        if refused >= 3:
            break
        host, tenant, site = board.split("/", 2)
        api = f"https://{host}/wday/cxs/{tenant}/{site}/jobs"
        seen, answered = set(), False
        for q in WD_QUERIES:
            for offset in (0, 20):
                time.sleep(gap)
                try:
                    r = requests.post(api, json={"appliedFacets": {}, "limit": 20, "offset": offset, "searchText": q},
                                      headers=WD_HDR, timeout=20)
                except requests.RequestException:
                    break
                if r.status_code == 429:
                    refused += 1
                    time.sleep(30)
                    break
                if not r.ok:
                    break
                answered, refused = True, 0
                posts = r.json().get("jobPostings") or []
                for j in posts:
                    path = j.get("externalPath") or ""
                    if not path or path in seen or not family_of(j.get("title", "")):
                        continue
                    seen.add(path)
                    loc = j.get("locationsText") or ""
                    remote = "remote" in (j.get("remoteType") or "").lower()
                    out.append({"symbol": sym, "ats": "workday", "board": board, "job_id": path, "title": j["title"],
                                "location": "" if re.match(r"\d+ locations", loc, re.I) else loc, "remote": remote,
                                "country": None, "url": f"https://{host}/{site}{path}", "posted_at": _wd_date(j.get("postedOn"), today)})
                if len(posts) < 20 or offset + 20 >= (r.json().get("total") or 0):
                    break
        ok += answered
    # each match's own page: every location, the country, the posting date and the text (for a stated pay range)
    per_board: dict[str, int] = defaultdict(int)
    for j in sorted(out, key=lambda j: j["posted_at"] or "", reverse=True):
        if per_board[j["board"]] >= WD_DETAILS:
            continue
        per_board[j["board"]] += 1
        if refused >= 3:
            break
        host, tenant, site = j["board"].split("/", 2)
        time.sleep(gap)
        try:
            r = requests.get(f"https://{host}/wday/cxs/{tenant}/{site}{j['job_id']}", headers=WD_HDR, timeout=20)
        except requests.RequestException:
            continue
        if r.status_code == 429:
            refused += 1
            time.sleep(30)
            continue
        info = (r.json() if r.ok else {}).get("jobPostingInfo") or {}
        locs = [info.get("location") or "", *(info.get("additionalLocations") or [])]
        if any(locs):
            j["location"] = "; ".join(l for l in locs if l)
        j["country"] = (info.get("country") or {}).get("descriptor")
        j["remote"] = j["remote"] or "remote" in (info.get("remoteType") or "").lower()
        j["posted_at"] = info.get("startDate") or j["posted_at"]
        j["_desc"] = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(info.get("jobDescription") or "")))
    return out, ok


# ----------------------------------------------------------------------------- employers from public job feeds

# staffing agencies, gig platforms and job reposters: not the employer, so not a credible source of an opening
NOT_EMPLOYER = re.compile(r"staffing|recruit|talent|\bhire\b|hiring|jobgether|mercor|outlier|turing|crossover|toptal|braintrust|"
                          r"remotasks|allegis|appen\b|telus|dataannotation|alignerr|lensa|dice\b|jobot|robert half|teksystems|insight global|"
                          r"randstad|adecco|kforce|aerotek|manpower|kelly services|hays\b|apex systems|cybercoders|motion recruitment|"
                          r"virtual vocations|flexjobs|clickjobs|jooble|upwork|fiverr|freelance", re.I)
FEEDS = {
    "remotive": "https://remotive.com/api/remote-jobs",
    "jobicy": "https://jobicy.com/api/v2/remote-jobs?count=100&geo=usa",
    "remoteok": "https://remoteok.com/api",
    "himalayas": "https://himalayas.app/jobs/api?limit=20&offset={offset}",
}
# Northeast Florida and remote-first employers worth checking by name every month, whether or not a feed names them
SEED = ["Availity", "Fanatics", "Crowley", "Florida Blue", "GuideWell", "VyStar", "Web.com", "Newfold Digital", "Redwire",
        "Haskell", "Black Knight", "Medical Properties", "Southeastern Grocers", "Brightway Insurance", "Feature Films for Families",
        "Rethink First", "Treace Medical", "Hightower", "Paysafe", "Mayo Clinic", "Baptist Health", "Jacksonville Jaguars",
        "Gate Petroleum", "Acosta", "Swisher", "Stellar", "Suddath", "Firehouse Subs", "Florida East Coast Railway", "Landstar",
        "GitLab", "Zapier", "Automattic", "Doist", "Buffer", "Help Scout", "Gusto", "Deel", "Remote", "Oyster", "Toggl",
        "Canonical", "Elastic", "HashiCorp", "Sourcegraph", "Wikimedia", "Mozilla", "Duolingo", "Coursera", "Udemy", "Grammarly",
        "Calendly", "Loom", "Miro", "Notion", "Airtable", "Webflow", "Hotjar", "Kajabi", "Teachable", "Thinkific", "Docebo",
        "Articulate", "Highspot", "Seismic", "Mindtickle", "Gong", "Outreach", "Salesloft", "Lessonly", "WorkRamp", "Absorb",
        "360Learning", "Guru", "Spekit", "Showpad", "Allego", "Brainshark", "Clari", "Chili Piper", "Clay", "Apollo"]


FEED_LOGOS: dict[str, str] = {}  # employer name -> logo URL, filled by feed_employers


def feed_employers() -> dict[str, str]:
    """Company names in the public remote-job feeds, with the feed that named them. One or a few calls per feed.
    Logos the feeds publish land in FEED_LOGOS."""
    names: dict[str, str] = {}

    def add(name, src, logo=None):
        name = re.sub(r"\s+", " ", str(name or "")).strip()
        if 2 < len(name) < 60 and not NOT_EMPLOYER.search(name):
            names.setdefault(name, src)
            if isinstance(logo, str) and logo.startswith("https://"):
                FEED_LOGOS.setdefault(name, logo)

    r = _get(FEEDS["remotive"])
    for j in (r.json().get("jobs", []) if r is not None and r.ok else []):
        add(j.get("company_name"), "Remotive", j.get("company_logo"))
    r = _get(FEEDS["jobicy"])
    for j in (r.json().get("jobs", []) if r is not None and r.ok else []):
        add(j.get("companyName"), "Jobicy", j.get("companyLogo"))
    r = _get(FEEDS["remoteok"])
    for j in (r.json() if r is not None and r.ok and isinstance(r.json(), list) else []):
        if isinstance(j, dict):
            add(j.get("company"), "Remote OK", j.get("company_logo") or j.get("logo"))
    for offset in range(0, 400, 20):
        r = _get(FEEDS["himalayas"].format(offset=offset))
        jobs = r.json().get("jobs", []) if r is not None and r.ok else []
        for j in jobs:
            add(j.get("companyName"), "Himalayas", j.get("companyLogo"))
        if not jobs:
            break
        time.sleep(1)
    for n in SEED:
        names.setdefault(n, "Seed list")
    return names


def norm_name(name: str) -> str:
    """Company name without punctuation or legal suffixes, for matching a feed's name to a listed company."""
    n = re.sub(r"[^a-z0-9 ]", " ", (name or "").lower())
    n = re.sub(r"\b(inc|incorporated|corp|corporation|co|company|holdings|group|ltd|limited|plc|llc|lp|sa|nv|ag|the|class [a-z])\b", " ", n)
    return re.sub(r"\s+", " ", n).strip()


def find_board(name: str):
    """(ats, board, url) on a public job-board API under this employer's name, or None."""
    for slug in _slugs(name, None, re.sub(r"[^a-z0-9]", "", name.lower())):
        found = _api_board(slug)
        if found:
            return found
    return None


PULLABLE = {"greenhouse", "lever", "ashby", "smartrecruiters"}


def pull_all(boards: list[tuple[str, str, str]], workers: int = 6) -> tuple[list[dict], int]:
    """boards: (key, ats, board). Returns matching postings and how many boards answered."""
    matches, ok = [], 0
    api_boards = [b for b in boards if b[1] in PULLABLE]
    wd = defaultdict(list)
    # half the Workday boards each night: postings stay listed for two days, so every board is fresh in the export
    parity = dt.date.today().toordinal() % 2
    for key, ats, board in boards:
        if ats == "workday" and sum(map(ord, board)) % 2 == parity:
            wd[board.split("/")[0].split(".", 1)[1]].append((key, board))  # cluster, e.g. wd5.myworkdayjobs.com

    def one(b):
        sym, ats, board = b
        try:
            return sym, ats, board, fetch_jobs(ats, board)
        except Exception:
            return sym, ats, board, None

    with ThreadPoolExecutor(workers) as pool:
        for sym, ats, board, jobs in pool.map(one, api_boards):
            if jobs is None:
                continue
            ok += 1
            for j in jobs:
                fam = family_of(j["title"])
                if fam:
                    raw = j.pop("_raw", None)
                    matches.append({**j, "symbol": sym, "ats": ats, "board": board, "family": fam, "_raw": raw,
                                    "where_tag": where_of(j["location"], j["remote"], j.get("country"))})

    # Workday: clusters in parallel, each read slowly
    if wd:
        with ThreadPoolExecutor(min(8, len(wd))) as pool:
            for posts, n in pool.map(fetch_workday_cluster, wd.values()):
                ok += n
                for j in posts:
                    matches.append({**j, "family": family_of(j["title"]), "_raw": None,
                                    "where_tag": where_of(j["location"], j["remote"], j.get("country"))})
        print(f"    workday: {sum(len(v) for v in wd.values())} boards on {len(wd)} clusters")

    # posting text for every match: pay range, and the USD check below
    with ThreadPoolExecutor(workers) as pool:
        descs = list(pool.map(lambda m: m.get("_desc") or description_text(m["ats"], m["board"], m), matches))
    for m, d in zip(matches, descs):
        m["_desc"] = d
        m["pay_min"], m["pay_max"] = pay_of(m["ats"], m, d)

    # roles outside the US stay only when they are remote and pay in US dollars
    abroad = [m for m in matches if m["where_tag"] == "international"]
    candidates = [m for m in abroad if is_remote(m["location"], m["remote"])]
    with ThreadPoolExecutor(workers) as pool:
        usd = list(pool.map(lambda m: pays_usd(m["ats"], m["board"], m), candidates))
    keep = {id(m) for m, ok_usd in zip(candidates, usd) if ok_usd}
    print(f"    outside the US: {len(abroad)}, remote: {len(candidates)}, remote and paid in USD: {len(keep)}")
    matches = [m for m in matches if m["where_tag"] != "international" or id(m) in keep]
    for m in matches:
        m["level"] = level_of(m["title"])
        m.pop("_raw", None)
        m.pop("_desc", None)
        m.pop("board", None)
    return matches, ok


def dumps(v) -> str:
    return json.dumps(v, default=str)

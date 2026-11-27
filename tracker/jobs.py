"""Job screener: financial health score, careers discovery and job pulls.

Health score: for every US company, five pillars scored as percentiles within its sector, then averaged.
Careers: for the healthiest companies, find the hiring system from the company website, or by checking the
public job-board APIs that Greenhouse, Lever, Ashby and SmartRecruiters publish for exactly this purpose.
Jobs: pull openings only from those official public APIs. Workday, iCIMS and other systems get a link to the
company's own job search instead; nothing is scraped.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import re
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

FAMILIES = [
    ("AI", re.compile(r"\b(ai|a\.i\.|artificial intelligence|llm|genai|generative|nlp|computer vision|prompt engineer)\b", re.I)),
    ("Data science and ML", re.compile(r"data scien|machine learning|\bml\b|mlops|statistician|quantitative (analyst|researcher)|applied scientist|research scientist", re.I)),
    ("Data engineering", re.compile(r"data engineer|analytics engineer|\betl\b|data platform|data architect|data warehouse|database (engineer|developer|administrator)|big data|data infrastructure|data ops|dataops", re.I)),
    ("Analytics and BI", re.compile(r"data analyst|analytics|business intelligence|\bbi\b|insights analyst|reporting analyst|data visuali[sz]ation|tableau|power bi|data governance|data quality|data steward", re.I)),
]
EXCLUDE = re.compile(r"\b(sales|account executive|account manager|recruit|talent acquisition|intern|internship|co-op|attorney|counsel|nurse|driver|technician)\b", re.I)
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


# ----------------------------------------------------------------------------- barrier to entry

# titles that are almost always gated by a coding screen
CODE_TITLE = re.compile(r"engineer|developer|programmer|scientist|architect|researcher|\bsde\b|\bml\b|machine learning|"
                        r"\bmle\b|devops|\bsre\b", re.I)
# hiring steps of that nature, named in the posting
ASSESS = re.compile(r"hackerrank|codesignal|codility|leetcode|coderpad|\bkarat\b|hirevue|testgorilla|take[- ]home|"
                    r"coding (challenge|test|assessment|exercise|interview|round|screen)|live[- ]coding|whiteboard|"
                    r"pair[- ]programming|online assessment|technical (assessment|screen|screening|exercise|challenge|"
                    r"interview|test)|system design (interview|round)|(skills?|aptitude|cognitive) (assessment|test)", re.I)
# signs of a conversation-led process
PERSONAL = re.compile(r"(conversation|chat|call|meet) with (the |our )?hiring manager|meet the team|get to know (you|each other)|"
                      r"informal (chat|conversation|interview)|coffee chat|no (coding|technical) (test|assessment|exercise)|"
                      r"we read every application|personally review", re.I)


def barrier_of(title: str, text: str) -> tuple[str, str]:
    """('low' | 'high', short reason). Low means no coding test is named or implied by the title; its reason is
    empty unless the posting signals a conversation-led process."""
    m = ASSESS.search(text or "")
    if m:
        return "high", f"Mentions {m.group(0).lower()}"
    if CODE_TITLE.search(title or ""):
        return "high", "Engineering title, coding screens are typical"
    p = PERSONAL.search(text or "")
    if p:
        return "low", f"Mentions {p.group(0).lower()}"
    return "low", ""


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


PULLABLE = {"greenhouse", "lever", "ashby", "smartrecruiters"}


def pull_all(boards: list[tuple[str, str, str]], workers: int = 6) -> tuple[list[dict], int]:
    """boards: (symbol, ats, board). Returns matching postings and how many boards answered."""
    matches, ok = [], 0

    def one(b):
        sym, ats, board = b
        try:
            return sym, ats, board, fetch_jobs(ats, board)
        except Exception:
            return sym, ats, board, None

    with ThreadPoolExecutor(workers) as pool:
        for sym, ats, board, jobs in pool.map(one, boards):
            if jobs is None:
                continue
            ok += 1
            for j in jobs:
                fam = family_of(j["title"])
                if fam:
                    raw = j.pop("_raw", None)
                    matches.append({**j, "symbol": sym, "ats": ats, "board": board, "family": fam, "_raw": raw,
                                    "where_tag": where_of(j["location"], j["remote"], j.get("country"))})

    # posting text for every match: barrier check, and the USD check below
    with ThreadPoolExecutor(workers) as pool:
        descs = list(pool.map(lambda m: description_text(m["ats"], m["board"], m), matches))
    for m, d in zip(matches, descs):
        m["_desc"] = d
        m["barrier"], m["barrier_why"] = barrier_of(m["title"], d)

    # roles outside the US stay only when they are remote and pay in US dollars
    abroad = [m for m in matches if m["where_tag"] == "international"]
    candidates = [m for m in abroad if is_remote(m["location"], m["remote"])]
    with ThreadPoolExecutor(workers) as pool:
        usd = list(pool.map(lambda m: pays_usd(m["ats"], m["board"], m), candidates))
    keep = {id(m) for m, ok_usd in zip(candidates, usd) if ok_usd}
    print(f"    outside the US: {len(abroad)}, remote: {len(candidates)}, remote and paid in USD: {len(keep)}")
    matches = [m for m in matches if m["where_tag"] != "international" or id(m) in keep]
    for m in matches:
        m.pop("_raw", None)
        m.pop("_desc", None)
        m.pop("board", None)
    return matches, ok


def dumps(v) -> str:
    return json.dumps(v, default=str)

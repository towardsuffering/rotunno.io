"""Where to work: federal labor data by industry, from the Bureau of Labor Statistics public API,
with FRED's public CSV downloads as the fallback (FRED turns away some cloud hosts, GitHub's runners among them).

Eleven BLS industry groups (supersectors), each with US employment (CES),
job openings, hires and quits rates (JOLTS) and average hourly earnings (CES). FMP industries map onto
the same groups so company results line up with the federal numbers.
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import os
import time

import requests

UA = {"User-Agent": "rotunno-work-dashboard/1.0"}
FRED_CSV = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={}"

# key, name, US jobs, JOLTS code, hourly earnings
GROUPS = [
    ("mining", "Mining and logging", "USMINE", "110099", "CES1000000003"),
    ("construction", "Construction", "USCONS", "2300", "CES2000000003"),
    ("manufacturing", "Manufacturing", "MANEMP", "3000", "CES3000000003"),
    ("trade", "Trade, transportation and utilities", "USTPU", "4000", "CES4000000003"),
    ("information", "Information", "USINFO", "5100", "CES5000000003"),
    ("financial", "Financial activities", "USFIRE", "510099", "CES5500000003"),
    ("professional", "Professional and business services", "USPBS", "540099", "CES6000000003"),
    ("health", "Education and health services", "USEHS", "6000", "CES6500000003"),
    ("leisure", "Leisure and hospitality", "USLAH", "7000", "CES7000000003"),
    ("other", "Other services", "USSERV", "8100", "CES8000000003"),
    ("government", "Government", "USGOVT", "9000", None),
]
# BLS ids: CES supersector code and 6-digit JOLTS industry code for each group
BLS_GROUP = {"mining": ("10", "110099"), "construction": ("20", "230000"), "manufacturing": ("30", "300000"),
             "trade": ("40", "400000"), "information": ("50", "510000"), "financial": ("55", "510099"),
             "professional": ("60", "540099"), "health": ("65", "600000"), "leisure": ("70", "700000"),
             "other": ("80", "810000"), "government": ("90", "900000")}
BLS_TOTALS = {"us_jobs": "CES0000000001", "us_unrate": "LNS14000000", "cpi": "CUSR0000SA0",
              "us_openings": "JTS000000000000000JOR", "us_hires": "JTS000000000000000HIR",
              "us_quits": "JTS000000000000000QUR", "us_ahe": "CES0500000003"}
BLS_URL = "https://api.bls.gov/publicAPI/{}/timeseries/data/"
TOTALS = {"us_jobs": "PAYEMS", "us_unrate": "UNRATE", "cpi": "CPIAUCSL",
          "us_openings": "JTSJOR", "us_hires": "JTSHIR", "us_quits": "JTSQUR", "us_ahe": "CES0500000003"}


def jolts_ids(code: str, measure: str) -> list[str]:
    """Seasonally adjusted first; a few industries publish only the unadjusted series."""
    return [f"JTS{code}{measure}", f"JTU{code}{measure}"]


def fetch(series_id: str, start: str = "2016-01-01") -> list[tuple[str, float]] | None:
    for attempt in range(3):
        try:
            r = requests.get(FRED_CSV.format(series_id), headers=UA, timeout=30)
            if r.status_code == 404:
                return None
            r.raise_for_status()
            if "<html" in r.text[:200].lower():
                return None
            out = []
            for row in csv.reader(io.StringIO(r.text)):
                if len(row) == 2 and row[0][:1].isdigit() and row[0] >= start:
                    try:
                        out.append((row[0], float(row[1])))
                    except ValueError:
                        pass  # "." marks a missing month
            return out
        except requests.RequestException:
            time.sleep(3 * (attempt + 1))
    return None


def wanted() -> list[tuple[str, list[str]]]:
    """(stored name, candidate FRED ids) for every series the dashboard reads."""
    out = [(k, [v]) for k, v in TOTALS.items()]
    for key, _, us, jolts, ahe in GROUPS:
        out.append((f"{key}.us_jobs", [us]))
        for m, name in (("JOR", "openings"), ("HIR", "hires"), ("QUR", "quits")):
            out.append((f"{key}.{name}", jolts_ids(jolts, m)))
        if ahe:
            out.append((f"{key}.ahe", [ahe]))
    return out


# FMP industry -> industry group, by each industry's main line of business
FMP_GROUP = {
    "mining": ["Aluminum", "Copper", "Gold", "Other Precious Metals", "Coal", "Uranium", "Industrial Materials",
               "Oil & Gas Drilling", "Oil & Gas Energy", "Oil & Gas Equipment & Services",
               "Oil & Gas Exploration & Production", "Oil & Gas Integrated"],
    "construction": ["Residential Construction", "Construction", "Engineering & Construction"],
    "manufacturing": ["Agricultural Inputs", "Chemicals", "Chemicals - Specialty", "Construction Materials",
                      "Paper, Lumber & Forest Products", "Steel", "Apparel - Footwear & Accessories",
                      "Apparel - Manufacturers", "Auto - Manufacturers", "Auto - Parts", "Auto - Recreational Vehicles",
                      "Furnishings, Fixtures & Appliances", "Luxury Goods", "Packaging & Containers",
                      "Agricultural Farm Products", "Beverages - Alcoholic", "Beverages - Non-Alcoholic",
                      "Beverages - Wineries & Distilleries", "Food Confectioners", "Packaged Foods",
                      "Household & Personal Products", "Tobacco", "Oil & Gas Refining & Marketing", "Solar",
                      "Drug Manufacturers - General", "Drug Manufacturers - Specialty & Generic",
                      "Medical - Pharmaceuticals", "Medical - Devices", "Medical - Instruments & Supplies",
                      "Medical - Specialties", "Aerospace & Defense", "Agricultural - Machinery",
                      "Business Equipment & Supplies", "Conglomerates", "Electrical Equipment & Parts",
                      "Industrial - Machinery", "Industrial - Pollution & Treatment Controls", "Industrial - Specialties",
                      "Manufacturing - Metal Fabrication", "Manufacturing - Miscellaneous", "Manufacturing - Textiles",
                      "Manufacturing - Tools & Accessories", "Communication Equipment", "Computer Hardware",
                      "Consumer Electronics", "Hardware, Equipment & Parts", "Semiconductors"],
    "trade": ["Apparel - Retail", "Auto - Dealerships", "Department Stores", "Home Improvement", "Specialty Retail",
              "Discount Stores", "Food Distribution", "Grocery Stores", "Oil & Gas Midstream", "Medical - Distribution",
              "Airlines, Airports & Air Services", "Industrial - Distribution", "Integrated Freight & Logistics",
              "Marine Shipping", "Railroads", "Trucking", "Technology Distributors", "Industrial - Infrastructure Operations",
              "Diversified Utilities", "Independent Power Producers", "Regulated Electric", "Regulated Gas",
              "Regulated Water", "Renewable Utilities"],
    "information": ["Broadcasting", "Entertainment", "Internet Content & Information", "Publishing",
                    "Telecommunications Services", "Media & Entertainment", "Electronic Gaming & Multimedia",
                    "Software - Application", "Software - Infrastructure", "Medical - Healthcare Information Services"],
    "financial": ["Asset Management", "Asset Management - Cryptocurrency", "Asset Management - Global", "Banks",
                  "Banks - Diversified", "Banks - Regional", "Financial - Capital Markets", "Financial - Conglomerates",
                  "Financial - Credit Services", "Financial - Data & Stock Exchanges", "Financial - Mortgages",
                  "Insurance - Brokers", "Insurance - Diversified", "Insurance - Life", "Insurance - Property & Casualty",
                  "Insurance - Reinsurance", "Insurance - Specialty", "Investment - Banking & Investment Services",
                  "Medical - Healthcare Plans", "Rental & Leasing Services", "REIT - Diversified",
                  "REIT - Healthcare Facilities", "REIT - Hotel & Motel", "REIT - Industrial", "REIT - Mortgage",
                  "REIT - Office", "REIT - Residential", "REIT - Retail", "REIT - Specialty", "Real Estate - Development",
                  "Real Estate - Services"],
    "professional": ["Advertising Agencies", "Consulting Services", "Information Technology Services",
                     "Software - Services", "Environmental Services", "Waste Management", "Security & Protection Services",
                     "Specialty Business Services", "Staffing & Employment Services", "Biotechnology",
                     "Medical - Diagnostics & Research"],
    "health": ["Education & Training Services", "Medical - Care Facilities", "Medical - Equipment & Services"],
    "leisure": ["Gambling, Resorts & Casinos", "Leisure", "Restaurants", "Travel Lodging", "Travel Services"],
    "other": ["Personal Products & Services"],
}
INDUSTRY_GROUP = {ind: g for g, inds in FMP_GROUP.items() for ind in inds}


def bls_wanted() -> list[tuple[str, list[str]]]:
    """(stored name, candidate BLS ids): seasonally adjusted first, unadjusted JOLTS as the fallback."""
    out = [(k, [v]) for k, v in BLS_TOTALS.items()]
    for key, *_ in GROUPS:
        ss, jo = BLS_GROUP[key]
        out.append((f"{key}.us_jobs", [f"CES{ss}00000001"]))
        for m, name in (("JOR", "openings"), ("HIR", "hires"), ("QUR", "quits")):
            out.append((f"{key}.{name}", [f"JTS{jo}000000000{m}", f"JTU{jo}000000000{m}"]))
        if key != "government":
            out.append((f"{key}.ahe", [f"CES{ss}00000003"]))
    return out


def fetch_bls(ids: list[str]) -> dict[str, list[tuple[str, float]]]:
    """Monthly values for each id. A free BLS_API_KEY lifts the limits (50 ids and 20 years a call,
    500 calls a day); without one it is 25 ids, 10 years and 25 calls a day per address."""
    key = os.environ.get("BLS_API_KEY")
    per, years = (50, 19) if key else (25, 9)
    end = dt.date.today().year
    out: dict[str, list[tuple[str, float]]] = {}
    for i in range(0, len(ids), per):
        body = {"seriesid": ids[i:i + per], "startyear": str(end - years), "endyear": str(end)}
        if key:
            body["registrationkey"] = key
        for attempt in range(3):
            try:
                r = requests.post(BLS_URL.format("v2" if key else "v1"), json=body, headers=UA, timeout=60)
                d = r.json()
                if d.get("status") != "REQUEST_SUCCEEDED":
                    print(f"    BLS: {d.get('status')} {d.get('message')}")
                    break
                for sr in d["Results"]["series"]:
                    pts = []
                    for row in sr.get("data", []):
                        if row["period"].startswith("M") and row["period"] != "M13":
                            try:
                                pts.append((f"{row['year']}-{row['period'][1:]}-01", float(row["value"])))
                            except ValueError:
                                pass
                    if pts:
                        out[sr["seriesID"]] = sorted(pts)
                break
            except (requests.RequestException, ValueError):
                time.sleep(5 * (attempt + 1))
    return out


def fetch_all() -> tuple[dict[str, tuple[str, list[tuple[str, float]]]], list[str]]:
    """Every series the dashboard reads: BLS first, FRED for anything BLS didn't return."""
    got: dict[str, tuple[str, list[tuple[str, float]]]] = {}
    wanted = bls_wanted()
    first = fetch_bls([ids[0] for _, ids in wanted])
    for name, ids in wanted:
        if ids[0] in first:
            got[name] = (ids[0], first[ids[0]])
    retry = [(name, ids[1]) for name, ids in wanted if name not in got and len(ids) > 1]
    if retry:
        second = fetch_bls([i for _, i in retry])
        for name, i in retry:
            if i in second:
                got[name] = (i, second[i])
    for name, ids in wanted_fred_missing(got):
        for fid in ids:
            data = fetch(fid)
            if data:
                got[name] = (fid, data)
                break
    return got, [n for n, _ in wanted if n not in got]


def wanted_fred_missing(got) -> list[tuple[str, list[str]]]:
    return [(n, ids) for n, ids in wanted() if n not in got]

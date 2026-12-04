"""Where to work: federal labor data by industry, read from FRED's public CSV downloads (no key).

Eleven BLS industry groups (supersectors), each with US employment (CES),
job openings, hires and quits rates (JOLTS) and average hourly earnings (CES). FMP industries map onto
the same groups so company results line up with the federal numbers.
"""
from __future__ import annotations

import csv
import io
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

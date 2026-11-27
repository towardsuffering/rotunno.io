/**
 * Data access for the Florida Public Company Tracker.
 *
 * The nightly GitHub Action (tracker/ingest.py) publishes JSON to the tracker-data branch.
 * Builds read it from there; local dev reads public/data/florida-tracker/ when a local run exists.
 */
import fs from "node:fs";
import path from "node:path";

export const TRACKER_DATA_URL =
  "https://raw.githubusercontent.com/towardsuffering/rotunno.io/tracker-data/florida-tracker";
const LOCAL_DIR = path.resolve("public/data/florida-tracker");

export interface CompanySummary {
  symbol: string;
  name: string;
  city: string | null;
  sector: string | null;
  industry: string | null;
  exchange: string | null;
  market_cap: number | null;
  employees: number | null;
  image: string | null;
  price_date: string | null;
  price: number | null;
  change_1d: number | null;
  change_1y: number | null;
  fiscal_year: number | null;
  revenue: number | null;
  net_margin: number | null;
  pe_ratio: number | null;
  /** latest fiscal year, keys from METRICS in trackerMetrics.ts */
  metrics: Record<string, number>;
}

/** one fiscal year; keys match METRICS in trackerMetrics.ts */
export type Fundamentals = { fiscal_year: number } & Record<string, number | null>;

export type Peer = {
  symbol: string;
  name: string | null;
  city: string | null;
  state: string | null;
  market_cap: number | null;
} & Record<string, number | string | null>;

export interface NewsItem {
  published_at: string;
  title: string;
  publisher: string | null;
  site: string | null;
  url: string;
  image: string | null;
  summary: string | null;
}

export interface CompanyDetail {
  profile: {
    symbol: string;
    company_name: string;
    exchange: string | null;
    sector: string | null;
    industry: string | null;
    ceo: string | null;
    employees: number | null;
    website: string | null;
    address: string | null;
    city: string | null;
    state: string | null;
    zip: string | null;
    market_cap: number | null;
    price: number | null;
    beta: number | null;
    ipo_date: string | null;
    image: string | null;
    description: string | null;
  };
  prices: [string, number, number | null][]; // date, close, volume
  fundamentals: Fundamentals[];
  peers: Peer[];
  news: NewsItem[];
  /** per-company API snapshots keyed by source (grades, target, earnings, insider, dividends, segments, scores...) */
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  extra?: Record<string, any>;
}

export interface TrackerIndex {
  generated_at: string;
  benchmark: string;
  companies: CompanySummary[];
}

const cache = new Map<string, unknown>();

async function load<T>(file: string): Promise<T> {
  if (cache.has(file)) return cache.get(file) as T;
  const local = path.join(LOCAL_DIR, file);
  let data: T;
  if (process.env.TRACKER_REMOTE !== "1" && fs.existsSync(local)) {
    data = JSON.parse(fs.readFileSync(local, "utf8"));
  } else {
    const res = await fetch(`${TRACKER_DATA_URL}/${file}`);
    if (!res.ok) throw new Error(`tracker data ${file}: HTTP ${res.status}`);
    data = (await res.json()) as T;
  }
  cache.set(file, data);
  return data;
}

export const loadIndex = () => load<TrackerIndex>("companies.json");
export const loadBenchmark = () =>
  load<{ symbol: string; prices: [string, number][] }>("benchmark.json");
export const loadCompany = (symbol: string) => load<CompanyDetail>(`company/${symbol}.json`);

/** /jobs/ data: healthy companies, their openings, and a profile for each company with openings */
export interface JobsCompany {
  s: string; n: string; c: string | null; st: string | null; sec: string | null; ind: string | null;
  cap: number | null; emp: number | null; score: number; pillars: Record<string, number>; pio: number | null;
  ats: string | null; careers: string | null; jobs: number;
  p?: { ceo: string | null; web: string | null; desc: string | null; ipo: string | null; img: string | null; ex: string | null; addr: string | null };
  /** TTM ratios; margins, yields and payout are fractions */
  fin?: Partial<Record<"px" | "gm" | "om" | "nm" | "cr" | "qr" | "de" | "ic" | "pe" | "ps" | "pb" | "pfcf" | "dy" | "pay" | "alt", number>>;
}
export interface JobsPosting { s: string; t: string; f: string; loc: string | null; w: string; u: string; p: string; new: boolean; b: string; bw: string }
export interface JobsData { generated_at: string; rules: { score: number; min_cap: number }; companies: JobsCompany[]; jobs: JobsPosting[] }
export const loadJobs = () => load<JobsData>("jobs.json");
export const loadHealth = () =>
  load<{ checked_at: string; ok: boolean; checks: { check: string; ok: boolean; detail: string }[] }>(
    "health.json",
  );

// ---------------------------------------------------------------- formatting

export const fmtMoney = (v: number | null | undefined) => {
  if (v == null) return "n/a";
  const a = Math.abs(v);
  const s = v < 0 ? "-" : "";
  if (a >= 1e12) return `${s}$${(a / 1e12).toFixed(2)}T`;
  if (a >= 1e9) return `${s}$${(a / 1e9).toFixed(a >= 1e10 ? 1 : 2)}B`;
  if (a >= 1e6) return `${s}$${(a / 1e6).toFixed(a >= 1e7 ? 0 : 1)}M`;
  if (a >= 1e3) return `${s}$${(a / 1e3).toFixed(0)}K`;
  return `${s}$${a.toFixed(2)}`;
};

export const fmtPrice = (v: number | null | undefined) =>
  v == null ? "n/a" : `$${v.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

export const fmtPct = (v: number | null | undefined, signed = false, digits = 1) => {
  if (v == null || !Number.isFinite(v)) return "n/a";
  const s = (v * 100).toFixed(digits);
  return signed && v > 0 ? `+${s}%` : `${s}%`;
};

export const fmtNum = (v: number | null | undefined, digits = 1) =>
  v == null || !Number.isFinite(v) ? "n/a" : v.toLocaleString("en-US", { maximumFractionDigits: digits, minimumFractionDigits: digits });

export const fmtInt = (v: number | null | undefined) => (v == null ? "n/a" : v.toLocaleString("en-US"));

export const changeClass = (v: number | null | undefined) =>
  v == null ? "text-muted-foreground" : v > 0 ? "text-emerald-700 dark:text-emerald-400" : v < 0 ? "text-red-700 dark:text-red-400" : "";

export const citySlug = (city: string) => city.toLowerCase().replace(/[^a-z0-9]+/g, "-");

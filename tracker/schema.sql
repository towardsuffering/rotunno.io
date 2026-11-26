-- Florida Public Company Tracker warehouse (DuckDB).
-- Every load is append or upsert keyed on natural keys, so any job can rerun safely.

-- One row per job execution. The health check reads this table.
CREATE SEQUENCE IF NOT EXISTS ingest_run_seq;
CREATE TABLE IF NOT EXISTS ingest_run (
    run_id        BIGINT PRIMARY KEY DEFAULT nextval('ingest_run_seq'),
    job           VARCHAR NOT NULL,          -- universe | profiles | prices | fundamentals | peers | news | export
    started_at    TIMESTAMP NOT NULL,
    finished_at   TIMESTAMP,
    status        VARCHAR NOT NULL,          -- running | ok | failed
    api_calls     INTEGER DEFAULT 0,
    rows_written  INTEGER DEFAULT 0,
    error         VARCHAR
);

-- Every active US common stock the screener returns. first_seen/last_seen track listings and delistings.
CREATE TABLE IF NOT EXISTS universe (
    symbol        VARCHAR PRIMARY KEY,
    company_name  VARCHAR,
    exchange      VARCHAR,
    market_cap    DOUBLE,
    first_seen    DATE NOT NULL,
    last_seen     DATE NOT NULL
);

-- Latest profile per symbol (all US, so HQ state is known for everyone, including out of state peers).
CREATE TABLE IF NOT EXISTS company (
    symbol            VARCHAR PRIMARY KEY,
    company_name      VARCHAR,
    exchange          VARCHAR,
    sector            VARCHAR,
    industry          VARCHAR,
    ceo               VARCHAR,
    employees         INTEGER,
    website           VARCHAR,
    address           VARCHAR,
    city              VARCHAR,
    state             VARCHAR,
    zip               VARCHAR,
    market_cap        DOUBLE,
    price             DOUBLE,
    beta              DOUBLE,
    ipo_date          DATE,
    image             VARCHAR,
    description       VARCHAR,
    is_adr            BOOLEAN,
    is_actively_trading BOOLEAN,
    profiled_at       TIMESTAMP NOT NULL
);

-- Daily OHLCV, loaded incrementally from each symbol's last stored date.
CREATE TABLE IF NOT EXISTS price_daily (
    symbol    VARCHAR NOT NULL,
    date      DATE NOT NULL,
    open      DOUBLE,
    high      DOUBLE,
    low       DOUBLE,
    close     DOUBLE,
    volume    BIGINT,
    vwap      DOUBLE,
    loaded_at TIMESTAMP NOT NULL,
    PRIMARY KEY (symbol, date)
);

-- Annual fundamentals: ratios + key metrics + income statement, one row per fiscal year.
-- Typed columns feed the page; payload keeps every field FMP returned for later use.
CREATE TABLE IF NOT EXISTS fundamentals_annual (
    symbol                VARCHAR NOT NULL,
    fiscal_year           INTEGER NOT NULL,
    period_end            DATE,
    currency              VARCHAR,
    revenue               DOUBLE,
    net_income            DOUBLE,
    eps_diluted           DOUBLE,
    gross_margin          DOUBLE,
    operating_margin      DOUBLE,
    net_margin            DOUBLE,
    roe                   DOUBLE,
    roa                   DOUBLE,
    roic                  DOUBLE,
    current_ratio         DOUBLE,
    debt_to_equity        DOUBLE,
    pe_ratio              DOUBLE,
    price_to_book         DOUBLE,
    ev_to_ebitda          DOUBLE,
    dividend_yield        DOUBLE,
    fcf_yield             DOUBLE,
    market_cap            DOUBLE,
    payload               JSON,
    loaded_at             TIMESTAMP NOT NULL,
    PRIMARY KEY (symbol, fiscal_year)
);

-- FMP peer list, replaced per symbol on each refresh.
CREATE TABLE IF NOT EXISTS peer (
    symbol       VARCHAR NOT NULL,
    peer_symbol  VARCHAR NOT NULL,
    peer_name    VARCHAR,
    as_of        DATE NOT NULL,
    PRIMARY KEY (symbol, peer_symbol)
);

-- News, appended; a story can be tagged to more than one symbol.
CREATE TABLE IF NOT EXISTS news (
    symbol        VARCHAR NOT NULL,
    url           VARCHAR NOT NULL,
    published_at  TIMESTAMP,
    title         VARCHAR,
    publisher     VARCHAR,
    site          VARCHAR,
    image         VARCHAR,
    summary       VARCHAR,
    loaded_at     TIMESTAMP NOT NULL,
    PRIMARY KEY (symbol, url)
);

-- Tracked set: Florida HQ companies plus the benchmark. Peers get profiles and fundamentals only.
CREATE OR REPLACE VIEW florida_company AS
SELECT * FROM company
WHERE state = 'FL' AND exchange IN ('NYSE', 'NASDAQ', 'AMEX')
  AND coalesce(is_actively_trading, TRUE) AND NOT coalesce(is_adr, FALSE);

#!/usr/bin/env bash
# Load the slim market extract sitting in $HOME/news-replica into forge-news-postgres.
set -euo pipefail
ROOT="${HOME}/news-replica"
docker cp "$ROOT/dim_ticker.csv" forge-news-postgres:/tmp/dim_ticker.csv
docker cp "$ROOT/issuers.csv" forge-news-postgres:/tmp/issuers.csv
docker cp "$ROOT/filings.csv" forge-news-postgres:/tmp/filings.csv
docker cp "$ROOT/ticker_reference.csv" forge-news-postgres:/tmp/ticker_reference.csv
docker cp "$ROOT/ticker_fiscal_metrics.csv" forge-news-postgres:/tmp/ticker_fiscal_metrics.csv
docker cp "$ROOT/issuer_facts.csv" forge-news-postgres:/tmp/issuer_facts.csv
docker cp "$ROOT/daily_bars.csv" forge-news-postgres:/tmp/daily_bars.csv
docker exec -i forge-news-postgres psql -U forge_news -d forge_news -v ON_ERROR_STOP=1 <<'SQL'
CREATE TABLE IF NOT EXISTS dim_ticker (
    ticker_id SERIAL PRIMARY KEY,
    symbol TEXT UNIQUE,
    cik TEXT
);
CREATE TABLE IF NOT EXISTS issuers (
    cik TEXT PRIMARY KEY,
    ticker TEXT,
    exchange TEXT,
    legal_name TEXT,
    sic_description TEXT
);
CREATE TABLE IF NOT EXISTS filings (
    accession_number TEXT PRIMARY KEY,
    cik TEXT,
    form TEXT,
    filing_date DATE,
    report_date DATE,
    sec_url TEXT
);
CREATE TABLE IF NOT EXISTS ticker_reference (
    ticker TEXT,
    exchange TEXT,
    sector TEXT,
    industry TEXT
);
CREATE TABLE IF NOT EXISTS ticker_fiscal_metrics (
    ticker TEXT,
    period_end TEXT,
    metric_id TEXT,
    value DOUBLE PRECISION,
    unit TEXT
);
CREATE TABLE IF NOT EXISTS issuer_facts (
    cik TEXT,
    fact_key TEXT,
    value DOUBLE PRECISION,
    form TEXT
);
CREATE TABLE IF NOT EXISTS stock_bars_v2 (
    ticker_id INTEGER REFERENCES dim_ticker(ticker_id),
    interval_id SMALLINT,
    bar_ts TIMESTAMPTZ,
    open DOUBLE PRECISION,
    high DOUBLE PRECISION,
    low DOUBLE PRECISION,
    close DOUBLE PRECISION
);
TRUNCATE dim_ticker, issuers, filings, ticker_reference, ticker_fiscal_metrics, issuer_facts, stock_bars_v2 RESTART IDENTITY CASCADE;
COPY dim_ticker (symbol, cik) FROM '/tmp/dim_ticker.csv' WITH CSV;
COPY issuers (cik, ticker, exchange, legal_name, sic_description) FROM '/tmp/issuers.csv' WITH CSV;
COPY filings (accession_number, cik, form, filing_date, report_date, sec_url) FROM '/tmp/filings.csv' WITH CSV;
COPY ticker_reference (ticker, exchange, sector, industry) FROM '/tmp/ticker_reference.csv' WITH CSV;
COPY ticker_fiscal_metrics (ticker, period_end, metric_id, value, unit) FROM '/tmp/ticker_fiscal_metrics.csv' WITH CSV;
COPY issuer_facts (cik, fact_key, value, form) FROM '/tmp/issuer_facts.csv' WITH CSV;
CREATE TEMP TABLE daily_bar_load (symbol TEXT, bar_ts TIMESTAMPTZ, open DOUBLE PRECISION, high DOUBLE PRECISION, low DOUBLE PRECISION, close DOUBLE PRECISION);
COPY daily_bar_load FROM '/tmp/daily_bars.csv' WITH CSV;
INSERT INTO stock_bars_v2 (ticker_id, interval_id, bar_ts, open, high, low, close)
SELECT d.ticker_id, 6, b.bar_ts, b.open, b.high, b.low, b.close
FROM daily_bar_load b
JOIN dim_ticker d ON UPPER(d.symbol) = UPPER(b.symbol);
SQL
docker exec forge-news-postgres psql -U forge_news -d forge_news -c "SELECT COUNT(*) AS articles FROM raw_news_events; SELECT COUNT(*) AS bars FROM stock_bars_v2; SELECT COUNT(*) AS filings FROM filings;"

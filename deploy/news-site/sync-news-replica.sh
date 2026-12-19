#!/usr/bin/env bash
# Copy Granite news plus the slim company extract onto this host.
# Run where `ssh granite` works. A page render never calls this script.
# If GRANITE_NEWS_LAN_URL is set and /v1/health does not answer, the last copy stays.

set -euo pipefail
DEST="${NEWS_REPLICA_DIR:-/var/lib/forge-news}"
LAN_URL="${GRANITE_NEWS_LAN_URL:-}"
mkdir -p "$DEST"
if [[ -n "$LAN_URL" ]] && ! curl -fsS --max-time 3 "${LAN_URL%/}/v1/health" >/dev/null; then
  echo "replica unchanged: Granite LAN API is not reachable" | tee "$DEST/sync-status.txt"
  exit 0
fi
if [[ -z "$LAN_URL" && "${NEWS_SYNC_WITHOUT_LAN:-}" != "1" ]]; then
  echo "replica unchanged: GRANITE_NEWS_LAN_URL is not set" | tee "$DEST/sync-status.txt"
  exit 0
fi

SSH=(ssh -o BatchMode=yes -o ConnectTimeout=20 granite)
REMOTE_SQL=$(cat <<'SQL'
docker exec forge-market-postgres psql -U forge_market -d forge_market -v ON_ERROR_STOP=1 -c "COPY (SELECT symbol, cik FROM dim_ticker) TO STDOUT WITH CSV" > /tmp/dim_ticker.csv
docker exec forge-market-postgres psql -U forge_market -d forge_market -v ON_ERROR_STOP=1 -c "COPY (SELECT cik, ticker, exchange, legal_name, sic_description FROM issuers) TO STDOUT WITH CSV" > /tmp/issuers.csv
docker exec forge-market-postgres psql -U forge_market -d forge_market -v ON_ERROR_STOP=1 -c "COPY (SELECT f.accession_number, f.cik, f.form, f.filing_date, f.report_date, f.sec_url FROM filings f) TO STDOUT WITH CSV" > /tmp/filings.csv
docker exec forge-market-postgres psql -U forge_market -d forge_market -v ON_ERROR_STOP=1 -c "COPY (SELECT ticker, exchange, sector, industry FROM ticker_reference) TO STDOUT WITH CSV" > /tmp/ticker_reference.csv
docker exec forge-market-postgres psql -U forge_market -d forge_market -v ON_ERROR_STOP=1 -c "COPY (SELECT ticker, period_end, metric_id, value, unit FROM ticker_fiscal_metrics) TO STDOUT WITH CSV" > /tmp/ticker_fiscal_metrics.csv
docker exec forge-market-postgres psql -U forge_market -d forge_market -v ON_ERROR_STOP=1 -c "COPY (SELECT f.cik, f.fact_key, f.value, f.form FROM issuer_facts f) TO STDOUT WITH CSV" > /tmp/issuer_facts.csv
docker exec forge-market-postgres psql -U forge_market -d forge_market -v ON_ERROR_STOP=1 -c "COPY (SELECT d.symbol, b.bar_ts, b.open, b.high, b.low, b.close FROM stock_bars_v2 b JOIN dim_ticker d ON d.ticker_id = b.ticker_id WHERE b.interval_id = 6) TO STDOUT WITH CSV" > /tmp/daily_bars.csv
docker exec forge-market-postgres pg_dump -U forge_market -Fc forge_market_news -f /tmp/forge_market_news.dump
docker cp forge-market-postgres:/tmp/forge_market_news.dump /tmp/forge_market_news.dump
SQL
)
"${SSH[@]}" "bash -s" <<<"$REMOTE_SQL"
mkdir -p "$DEST/extract"
scp -o BatchMode=yes granite:/tmp/forge_market_news.dump "$DEST/forge_market_news.dump"
for name in dim_ticker issuers filings ticker_reference ticker_fiscal_metrics issuer_facts daily_bars; do
  scp -o BatchMode=yes "granite:/tmp/${name}.csv" "$DEST/extract/${name}.csv"
done
date -u +%Y-%m-%dT%H:%M:%SZ | tee "$DEST/synced-at.txt"
echo "replica files updated" | tee "$DEST/sync-status.txt"

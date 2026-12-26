# news.forgedc.net

Mercury serves this site from its own copy of the news database and a slim extract of company identity, filings, fiscal facts, and daily bars. The browser does not call Granite. Pages are rendered on request. There is no file per ticker.

Public name: `https://news.forgedc.net`. The Mercury tunnel sends that hostname to `http://127.0.0.1:9796`.

## Routes

- `/` portal of stored markets and ecosystem files
- `/companies` paged ticker index
- `/market/{code}` headlines and brief for one market
- `/ecosystem/{id}` every map under `forge-market/config/ecosystems`
- `/quote/{symbol}` identity, filings, daily chart, news, and the brief
- `/article/{id}` title, score, and the outbound source link
- `/search?q=` title search
- `/developers` API offer
- `/api/v1/...` the same facts as JSON, with `Authorization: Bearer`

The API omits article bodies and filing prose. An ineligible tone mean is null.

## Sync

`sync-news-replica.sh` pulls only when `GRANITE_NEWS_LAN_URL` answers `/v1/health`, or when `NEWS_SYNC_WITHOUT_LAN=1` for an operator run that already has `ssh granite`. If the LAN is down, the last copy stays. The page process does not run this script.

Set `NEWS_DATABASE_URL` and `NEWS_API_KEYS` on `forge-news-site.service`. Set `NEWS_ECOSYSTEM_DIR` to the ecosystem YAML directory and `KITCHENSINK_ROOT` to the Kitchen Sink checkout.

With `NEWS_SITE_WORKSPACE=1`, `/companies` loads the SIC industry catalog and per-ticker detected · saved · failed counts from Granite Market Studio (not from the Mercury replica). Configure:

- `NEWS_STUDIO_API_URL` — base through `/api/news`, for example `https://granite.forgedc.net/v1/app-gateways/market-studio/api/news`
- `NEWS_STUDIO_API_TOKEN` — bearer for that gateway (optional if `NEWS_BODY_API_TOKEN` is already set for article bodies)

If unset, `NEWS_STUDIO_API_URL` is derived from `NEWS_BODY_API_URL` by dropping the `/bodies` suffix. When Studio is unreachable, the page shows a warning and falls back to the replica symbol list only.

Article body text still uses `NEWS_BODY_API_URL` and `NEWS_BODY_API_TOKEN` separately.

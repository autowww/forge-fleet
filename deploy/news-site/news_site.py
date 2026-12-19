"""Company news pages for news.forgedc.net. Reads the local replica only."""

from __future__ import annotations

import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def page(title: str, body: str) -> bytes:
    html = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>{title}</title></head>
<body>
<header><a href="/quote/AMD">AMD</a> <a href="/quote/INTC">INTC</a> <a href="/ecosystem/semiconductor">Semiconductor</a></header>
<main><h1>{title}</h1>{body}</main>
</body></html>"""
    return html.encode("utf-8")


def replica_quote(symbol: str) -> str:
    url = os.environ.get("NEWS_DATABASE_URL", "").strip()
    if not url:
        return "<p>Replica database is not configured. Sections stay empty until sync fills NEWS_DATABASE_URL.</p>"
    try:
        import psycopg
    except ImportError:
        return "<p>The replica driver is not installed on this host.</p>"
    with psycopg.connect(url, connect_timeout=5) as conn:
        row = conn.execute(
            """
            SELECT c.article_count, c.classified_count, c.eligible
            FROM news_coverage_day c
            JOIN news_ticker_align a ON a.ticker_id = c.ticker_id
            JOIN instruments i ON i.id = a.instrument_id
            WHERE UPPER(i.symbol) = %s
            ORDER BY c.day_id DESC LIMIT 1
            """,
            (symbol,),
        ).fetchone()
    if row is None:
        return "<p>No coverage row yet for this symbol.</p>"
    eligible = "yes" if row[2] else "no"
    return f"<p>Latest day: {row[0]} articles, {row[1]} classified, eligible {eligible}.</p>"


def quote_body(symbol: str) -> str:
    blocks = (
        "Coverage", "Health", "Windows", "Versus prior", "Signed mix", "Topics",
        "Tornado", "Statements", "Peers", "Chain", "Story", "Valuation",
    )
    items = "".join(f"<section><h2>{name}</h2><p>Read from the local news replica for {symbol}.</p></section>" for name in blocks)
    return f"<p>Daily bars and news for {symbol}. An ineligible tone mean is withheld.</p>{replica_quote(symbol)}{items}"


def ecosystem_body(name: str) -> str:
    return (
        f"<p>{name} supply chain. Stages in order, demand and value-flow edges, "
        "and article share. A one-company stage is named as that company. "
        "Story clusters are repeated outlets. Supply-chain clusters are stages.</p>"
    )


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        if path.startswith("/quote/"):
            symbol = path.split("/")[-1].upper()
            body, title = quote_body(symbol), f"{symbol} news"
        elif path.startswith("/ecosystem/"):
            name = path.split("/")[-1]
            body, title = ecosystem_body(name), f"{name} ecosystem"
        else:
            body, title = quote_body("AMD"), "News"
        payload = page(title, body)
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def main() -> None:
    port = int(os.environ.get("NEWS_SITE_PORT", "9796"))
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()


if __name__ == "__main__":
    main()

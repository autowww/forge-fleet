"""Admin console shell assets and unknown-inventory copy."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "fleet_server" / "static"


def test_admin_console_nav_and_assets() -> None:
    html = (STATIC / "admin.html").read_text(encoding="utf-8")
    assert 'id="fleet-console-nav"' in html
    assert 'data-console-page="overview"' in html
    assert 'data-console-page="nodes"' in html
    assert 'data-console-page="topology"' in html
    assert 'data-console-page="operations"' in html
    assert 'data-console-page="benchmarks"' in html
    assert "/admin/console-shell.js" in html
    assert "/admin/admin-console.css" in html
    for name in (
        "admin-console.css",
        "console-evidence.js",
        "console-views.js",
        "console-ops.js",
        "console-shell.js",
    ):
        assert (STATIC / name).is_file()


def test_console_evidence_treats_failed_inventory_as_unknown() -> None:
    js = (STATIC / "console-evidence.js").read_text(encoding="utf-8")
    views = (STATIC / "console-views.js").read_text(encoding="utf-8")
    assert "unknown inventory is never zero" in js
    assert "Unknown" in views
    cluster = (STATIC / "cluster.js").read_text(encoding="utf-8")
    assert "Unknown — container inventory did not return" in cluster

"""Admin dashboard HTML/JS smoke guards."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

ADMIN = Path(__file__).resolve().parents[1] / "fleet_server" / "static" / "admin.html"


def test_admin_inline_script_syntax() -> None:
    html = ADMIN.read_text(encoding="utf-8")
    scripts = re.findall(r"<script>([\s\S]*?)</script>", html)
    assert len(scripts) >= 3
    main = scripts[2]
    path = Path("/tmp/fleet-admin-main.js")
    path.write_text(main, encoding="utf-8")
    subprocess.run(["node", "--check", str(path)], check=True, capture_output=True, text=True)


def test_admin_no_fleet_app_tab_quote_regression() -> None:
    html = ADMIN.read_text(encoding="utf-8")
    assert '"></div></div>"' not in html
    assert "REMOTE_GIT_POLL_MS" in html


def test_admin_db_audits_tab() -> None:
    html = ADMIN.read_text(encoding="utf-8")
    assert 'id="fleet-tab-db-audits-btn"' in html
    assert 'id="fleet-tab-db-audits"' in html
    assert "/admin/db-audits.js" in html
    js = (ADMIN.parent / "db-audits.js").read_text(encoding="utf-8")
    assert "/v1/admin/db-audits/runs" in js
    assert "Run cluster audit" in ADMIN.read_text(encoding="utf-8")
    assert "btn-danger" not in js


def test_admin_remote_scope_ui() -> None:
    html = ADMIN.read_text(encoding="utf-8")
    assert 'id="fleet-scope-select"' in html
    assert 'id="fleet-remote-peers-offcanvas"' in html
    assert "fleetScopedFetch" in html
    assert "fleet-tab-remote" not in html
    assert "loadRemoteDashboard" not in html


def test_admin_benchmarks_performance_shell() -> None:
    html = ADMIN.read_text(encoding="utf-8")
    assert 'id="fleet-perf-tablist"' in html
    assert 'id="fleet-perf-studio"' in html
    assert 'id="fleet-perf-main"' in html
    assert 'data-page="overview"' in html
    assert 'data-page="insights"' in html
    assert 'id="fleet-cap-fms-btn"' in html
    assert "/admin/performance-view.js" in html
    assert "/admin/performance-view.css" in html


def test_smoke_script_exists() -> None:
    smoke = Path(__file__).resolve().parents[1] / "scripts" / "smoke-admin-ui.mjs"
    assert smoke.is_file()

"""CLI entry: ``python -m fleet_server``."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import sqlite3
import sys
import threading
import time
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from fleet_server import (
    app_gateway,
    capacity,
    container_layout,
    container_templates,
    fleet_apps,
    forge_llm_rollout,
    forge_llm_service,
    forge_market_pattern_rollups_backfill,
    forge_market_studio_rollout,
    forge_market_source_overlay,
    host_processes,
    host_stats,
    infra_flow_submit,
    infra_flows,
    install_channel,
    lifecycle,
    managed_compose_service,
    edge_cache,
    operator_ui_settings,
    remote_peers,
    route_table,
    rollout_status,
    service_rollout,
    service_source_overlay,
    cursor_cli_job,
    agentic_dev_job,
    runner,
    self_update,
    store,
    telemetry_periods,
    telemetry_rollup,
    templates_catalog,
    thermal_llm_policy,
    upgrade_service,
    versioning,
    workspace_bundle,
)
from fleet_server import cleanup as fleet_cleanup
from fleet_server import migrations as fleet_migrations
from fleet_server import docker_gc as fleet_docker_gc
from fleet_server import memory_guardian, space_guardian
from fleet_server import capacity_policy
from fleet_server.test_fleet import spawn_test_fleet


def _compose_status_for_record(rec: dict[str, Any]) -> dict[str, Any]:
    if str(rec.get("type_id")) == "forge_llm":
        return forge_llm_service.status_for_record(rec)
    return managed_compose_service.status_for_record(rec)


def _managed_compose_record(
    rec: dict[str, Any], data_dir: Path
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    type_id = str(rec.get("type_id") or "").strip()
    eff = container_layout.effective_type_by_id(data_dir, type_id)
    if eff is None:
        return None, {"ok": False, "error": "unknown_type_id"}
    caps = eff.get("effective_capabilities")
    if not isinstance(caps, dict) or not bool(caps.get("api_manage_services")):
        return None, {"ok": False, "error": "unsupported_service_type"}
    return rec, None


def _json_bytes(obj: Any) -> bytes:
    return json.dumps(obj).encode("utf-8")


def _loopback_bind_only(host: str) -> bool:
    """True when the listen address accepts only same-machine connections (no LAN/WAN socket)."""
    h = (host or "").strip().lower()
    return h in ("127.0.0.1", "::1", "localhost")


class FleetHandler(BaseHTTPRequestHandler):
    server_version = versioning.fleet_server_version_string()
    db_path: Path
    expected_token: str

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _repo_root(self) -> Path:
        return Path(__file__).resolve().parent.parent

    def _send_raw(self, code: int, body: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_raw_with_headers(self, code: int, body: bytes, headers: dict[str, str]) -> None:
        self.send_response(code)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _serve_admin_shell(self) -> None:
        try:
            data = resources.files("fleet_server").joinpath("static/admin.html").read_bytes()
        except OSError:
            self._send_raw(500, b"admin bundle missing", "text/plain; charset=utf-8")
            return
        html = data.decode("utf-8")
        from fleet_server import dashboard_browser_bearer

        data_dir = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
        from fleet_server import fleet_admin_login

        if fleet_admin_login.requires_browser_login(self.headers):
            snippet = (
                "<script>(function(){try{localStorage.removeItem(\"forgeFleetAdminToken\");"
                "}catch(_e){}})();</script>"
            )
            html = html.replace("</head>", snippet + "</head>", 1)
        else:
            sync_raw = str(os.environ.get("FLEET_SYNC_DASHBOARD_BROWSER_BEARER") or "").strip().lower()
            sync_enabled = sync_raw in ("1", "true", "yes")
            if not sync_enabled and dashboard_browser_bearer.configured(data_dir):
                doc = operator_ui_settings._merge_defaults(operator_ui_settings._load_raw(data_dir))
                sync_enabled = str(doc.get("machine_role") or "").strip().lower() == "server"
            if sync_enabled:
                tok = dashboard_browser_bearer.read_bearer(data_dir)
                if tok:
                    snippet = (
                        "<script>(function(){try{var k=\"forgeFleetAdminToken\";"
                        "if(!localStorage.getItem(k))localStorage.setItem(k,"
                        + json.dumps(tok)
                        + ");localStorage.removeItem(\"forgeFleetActiveRemotePeer\");"
                        "}catch(_e){}})();</script>"
                    )
                    html = html.replace("</head>", snippet + "</head>", 1)
        self._send_raw(200, html.encode("utf-8"), "text/html; charset=utf-8")

    def _serve_admin_packaged_static(self, rel: str) -> None:
        """PNG etc. shipped under ``fleet_server/static/`` (e.g. GPU logos for ``/admin/``)."""
        rel = rel.replace("\\", "/").strip("/")
        if not rel or ".." in rel.split("/"):
            self._send_raw(404, b"", "text/plain; charset=utf-8")
            return
        parts = rel.split("/")
        if parts[0] != "gpu-logos" or len(parts) != 2:
            self._send_raw(404, b"", "text/plain; charset=utf-8")
            return
        name = parts[1]
        if not re.match(r"^[a-z0-9_-]+\.(png|webp|svg)$", name, re.I):
            self._send_raw(404, b"", "text/plain; charset=utf-8")
            return
        try:
            data = resources.files("fleet_server").joinpath("static", *parts).read_bytes()
        except OSError:
            self._send_raw(404, b"", "text/plain; charset=utf-8")
            return
        ext = Path(name).suffix.lower()
        ct = {".png": "image/png", ".webp": "image/webp", ".svg": "image/svg+xml"}.get(ext, "application/octet-stream")
        self.send_response(200)
        self.send_header("Content-Type", ct)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "public, max-age=86400")
        self.end_headers()
        self.wfile.write(data)

    def _serve_theme_css(self) -> None:
        p = self._repo_root() / "kitchensink" / "css" / "forgesdlc-pack-minimal.css"
        if not p.is_file():
            self._send_raw(404, b"/* kitchensink theme not present in checkout */\n", "text/css; charset=utf-8")
            return
        try:
            data = p.read_bytes()
        except OSError:
            self._send_raw(404, b"", "text/css; charset=utf-8")
            return
        self._send_raw(200, data, "text/css; charset=utf-8")

    def _serve_kitchensink_asset(self, rel: str) -> None:
        """Serve read-only CSS/JS from the ``kitchensink`` submodule (css/ or js/ only)."""
        rel = rel.replace("\\", "/").strip("/")
        if not rel or ".." in rel.split("/"):
            self._send_raw(404, b"", "text/plain; charset=utf-8")
            return
        root = (self._repo_root() / "kitchensink").resolve()
        target = (root / rel).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            self._send_raw(404, b"", "text/plain; charset=utf-8")
            return
        if not target.is_file():
            self._send_raw(404, b"/* not found */\n", "text/css; charset=utf-8")
            return
        ext = target.suffix.lower()
        if ext == ".css":
            ct = "text/css; charset=utf-8"
        elif ext == ".js":
            ct = "application/javascript; charset=utf-8"
        else:
            self._send_raw(403, b"", "text/plain; charset=utf-8")
            return
        parts_lower = {p.lower() for p in target.parts}
        if "css" not in parts_lower and "js" not in parts_lower:
            self._send_raw(403, b"", "text/plain; charset=utf-8")
            return
        try:
            data = target.read_bytes()
        except OSError:
            self._send_raw(404, b"", "text/plain; charset=utf-8")
            return
        self._send_raw(200, data, ct)

    def _read_binary_body(self, max_len: int) -> bytes:
        # do_PUT already consumed the body for the request guard and cached it; a second rfile.read() would block the
        # connection forever (observed 2026-11-06: every PUT /v1/jobs/{id}/workspace hung with 0 bytes answered).
        cached = getattr(self, "_cached_request_body", None)
        if cached is not None:
            self._cached_request_body = None
            return cached if 0 < len(cached) <= max_len else b""
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > max_len:
            return b""
        return self.rfile.read(n)

    def _read_json(self) -> dict[str, Any]:
        cached = getattr(self, "_cached_request_body", None)
        if cached is not None:
            self._cached_request_body = None
            raw = cached
        else:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > 4_000_000:
                return {}
            raw = self.rfile.read(n)
        try:
            o = json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return {}
        return o if isinstance(o, dict) else {}

    def _data_dir(self) -> Path:
        return Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()

    def _handle_environments(self, method: str, body: dict | None = None) -> bool:
        """Environment provisioning API (/v1/environments*).

        ``body`` must be passed by ``do_POST`` (which already consumed the
        request body); reading the body twice blocks forever on the socket.
        """
        from fleet_server import environments

        parsed = urlparse(self.path)
        path = parsed.path
        if not path.startswith("/v1/environments"):
            return False
        data_dir = self._data_dir()
        repo_root = self._repo_root()
        q = parse_qs(parsed.query)

        if method == "GET":
            if path == "/v1/environments/provision-log":
                self._send(200, environments.provision_log())
                return True
            if path == "/v1/environments/templates":
                app_q = (q.get("app") or [None])[0]
                from fleet_server import env_templates

                self._send(
                    200,
                    {"ok": True, "templates": env_templates.list_templates(app_id=app_q)},
                )
                return True
            if path == "/v1/environments/telemetry":
                from fleet_server import environment_stats

                rows = environment_stats.environment_telemetry_snapshot(data_dir)
                self._send(
                    200,
                    {
                        "ok": True,
                        "telemetry": rows,
                        "postgres": environment_stats.granite_postgres_flat(rows),
                        "count": len(rows),
                    },
                )
                return True
            if path == "/v1/environments":
                app_q = (q.get("app") or [None])[0]
                self._send(200, environments.list_environments(data_dir, app_id=app_q, repo_root=repo_root))
                return True
            m_ver = re.match(r"^/v1/environments/([^/]+)/versions$", path)
            if m_ver:
                conn = store.connect(self.server.db_path)
                try:
                    rows = store.list_environment_versions(conn, m_ver.group(1))
                finally:
                    conn.close()
                self._send(200, {"ok": True, "environment_id": m_ver.group(1), "versions": rows})
                return True
            m = re.match(r"^/v1/environments/([^/]+)$", path)
            if m:
                out = environments.get_environment(data_dir, m.group(1))
                self._send(200 if out.get("ok") else 404, out)
                return True
            return False

        if method == "POST":
            if body is None:
                body = self._read_json()
            if path == "/v1/environments":
                ports_raw = body.get("ports")
                ports = ports_raw if isinstance(ports_raw, dict) else None
                out = environments.schedule_provision(
                    data_dir,
                    repo_root,
                    app_id=str(body.get("app") or body.get("app_id") or ""),
                    env_id=str(body.get("env_id") or body.get("env") or ""),
                    template_id=str(body.get("template_id") or ""),
                    seed=str(body.get("seed") or "clean"),
                    replicate_from=str(body.get("replicate_from") or body.get("from") or "") or None,
                    ports=ports,
                )
                code = 200 if out.get("ok") else 400
                self._send(code, out)
                return True
            m_rep = re.match(r"^/v1/environments/([^/]+)/replicate$", path)
            if m_rep:
                out = environments.replicate_environment(
                    data_dir,
                    m_rep.group(1),
                    from_id=str(body.get("from") or body.get("replicate_from") or ""),
                    stop_source=bool(body.get("stop_source", True)),
                    restart_source=bool(body.get("restart_source", True)),
                )
                code = 200 if out.get("ok") else 400
                self._send(code, out)
                return True
            m_start = re.match(r"^/v1/environments/([^/]+)/start$", path)
            if m_start:
                out = environments.start_environment(data_dir, m_start.group(1))
                self._send(200 if out.get("ok") else 400, out)
                return True
            m_stop = re.match(r"^/v1/environments/([^/]+)/stop$", path)
            if m_stop:
                out = environments.stop_environment(data_dir, m_stop.group(1))
                self._send(200 if out.get("ok") else 400, out)
                return True
            m_rb = re.match(r"^/v1/environments/([^/]+)/rollback$", path)
            if m_rb:
                from fleet_server import rollout_slot

                record_id = m_rb.group(1)
                flow_env = rollout_slot.normalize_env_id(record_id)
                target_version = str(body.get("target_version") or "").strip()
                out = infra_flow_submit.submit_infra_flow(
                    data_dir,
                    self.server.db_path,
                    {
                        "flow_id": "market-studio-rollback",
                        "inputs": {
                            "environment": flow_env,
                            "target_version": target_version,
                        },
                    },
                )
                code = 201 if out.get("ok") else (409 if out.get("error") == "rollout_in_progress" else 400)
                self._send(code, out)
                return True
            return False

        if method == "DELETE":
            m = re.match(r"^/v1/environments/([^/]+)$", path)
            if m:
                purge = (q.get("purge_volumes") or ["0"])[0].strip().lower() in ("1", "true", "yes")
                out = environments.delete_environment(data_dir, m.group(1), purge_volumes=purge)
                code = 200 if out.get("ok") else 409 if out.get("error") == "environment_running" else 404
                self._send(code, out)
                return True
        return False

    def _handle_flows(self, method: str, body: dict | None = None) -> bool:
        parsed = urlparse(self.path)
        path = parsed.path
        if not path.startswith("/v1/flows"):
            return False
        if method == "GET":
            if path == "/v1/flows":
                self._send(200, {"ok": True, "flows": infra_flows.list_infra_flows()})
                return True
            m = re.match(r"^/v1/flows/([^/]+)$", path)
            if m:
                try:
                    doc = infra_flows.load_infra_flow(m.group(1))
                except (KeyError, FileNotFoundError, ValueError) as exc:
                    self._send(404, {"ok": False, "error": "not_found", "detail": str(exc)[:400]})
                    return True
                self._send(200, {"ok": True, "flow_id": m.group(1), "flow": doc})
                return True
            return False
        if method == "POST":
            if body is None:
                body = self._read_json()
            if path == "/v1/flows/submit":
                out = infra_flow_submit.submit_infra_flow(
                    self._data_dir(),
                    self.server.db_path,
                    body if isinstance(body, dict) else {},
                )
                if out.get("ok"):
                    code = 201
                elif out.get("error") == "rollout_in_progress":
                    code = 409
                else:
                    code = 400
                self._send(code, out)
                return True
        return False

    def _handle_app_gateway(self, method: str) -> bool:
        """True when the request was an app-gateway call and a response was sent."""
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/v1/app-gateways" and method == "GET":
            self._send(200, {"ok": True, "gateways": app_gateway.list_gateways(self._data_dir())})
            return True
        m = re.match(r"^/v1/app-gateways/([^/]+)(?:/(.*))?$", path)
        if not m:
            return False
        service_id = m.group(1)
        rest = m.group(2)
        data_dir = self._data_dir()
        if method == "OPTIONS":
            rec = app_gateway.load_gateway(data_dir, service_id)
            if rec is None:
                self._send(404, {"ok": False, "error": "gateway_not_found"})
                return True
            headers: dict[str, str] = {}
            app_gateway.apply_cors(headers, self.headers)
            self._send_raw_with_headers(204, b"", headers)
            return True
        if method == "PUT" and rest == "edge-cache":
            body = self._read_json()
            out = edge_cache.register_gateway_edge_cache(
                data_dir,
                service_id,
                body if isinstance(body, dict) else {},
            )
            code = 200 if out.get("ok") else (404 if out.get("error") == "gateway_not_found" else 400)
            self._send(code, out)
            return True
        if method == "PUT" and rest is None:
            body = self._read_json()
            try:
                rec = app_gateway.save_gateway(
                    data_dir,
                    {
                        "service_id": service_id,
                        "upstream": str(body.get("upstream") or ""),
                        "inject_bearer": body.get("inject_bearer", True),
                        "upstream_bearer": str(body.get("upstream_bearer") or ""),
                        "app_bearer_env": str(body.get("app_bearer_env") or ""),
                        "compose_root": str(body.get("compose_root") or ""),
                    },
                )
            except ValueError as exc:
                self._send(400, {"ok": False, "error": str(exc)[:400]})
                return True
            self._send(200, {"ok": True, "gateway": app_gateway.public_record(rec)})
            return True
        if method == "DELETE" and rest is None:
            if not app_gateway.delete_gateway(data_dir, service_id):
                self._send(404, {"ok": False, "error": "gateway_not_found"})
                return True
            self._send(200, {"ok": True, "deleted": service_id})
            return True
        if method == "GET" and rest is None:
            rec = app_gateway.load_gateway(data_dir, service_id)
            if rec is None:
                self._send(404, {"ok": False, "error": "gateway_not_found"})
                return True
            accept = (self.headers.get("Accept") or "").lower()
            if "text/html" not in accept:
                self._send(200, {"ok": True, "gateway": app_gateway.public_record(rec)})
                return True
            # Browsers opening the service URL get the upstream UI through the gateway.
        rec = app_gateway.load_gateway(data_dir, service_id)
        if rec is None:
            self._send(404, {"ok": False, "error": "gateway_not_found"})
            return True
        if (
            service_id == "market-studio"
            and method == "GET"
            and not (rest or "").startswith("api/")
            and not (rest or "").startswith("health")
            and not self._fleet_bearer_ok()
        ):
            from fleet_server import market_studio_login

            if not market_studio_login.market_user_credential(self.headers):
                accept = (self.headers.get("Accept") or "").lower()
                if "text/html" in accept or self._browser_navigation():
                    self.send_response(302)
                    self.send_header("Location", "/_forge_auth/start")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return True
        body = b""
        if method in {"POST", "PUT", "PATCH", "DELETE"}:
            # do_PUT caches the body it read for the request guard; reading rfile again blocks the connection forever.
            cached = getattr(self, "_cached_request_body", None)
            if cached is not None:
                self._cached_request_body = None
                body = cached if len(cached) <= app_gateway._MAX_PROXY_BODY else b""
            else:
                length = int(self.headers.get("Content-Length") or 0)
                if 0 < length <= app_gateway._MAX_PROXY_BODY:
                    body = self.rfile.read(length)
        lifecycle.proxy_enter()
        try:
            from fleet_server import market_studio_login

            forward_client_auth = False
            inject_upstream_bearer = True
            if service_id == "market-studio":
                fleet_expected = str(getattr(self.server, "expected_token", "") or "").strip()
                forward_client_auth, inject_upstream_bearer = market_studio_login.market_gateway_proxy_auth(
                    fleet_bearer_matched=self._fleet_bearer_matched(),
                    headers=self.headers,
                    fleet_expected=fleet_expected,
                )
            elif service_id == "cold-storage":
                forward_client_auth = True
                inject_upstream_bearer = False
            status, headers, payload = app_gateway.proxy(
                rec,
                method=method,
                rest_path=rest or "",
                query=parsed.query or "",
                req_headers=self.headers,
                body=body,
                data_dir=data_dir,
                forward_client_auth=forward_client_auth,
                inject_upstream_bearer=inject_upstream_bearer,
            )
        finally:
            lifecycle.proxy_exit()
        self._send_raw_with_headers(status, payload, headers)
        return True

    def _send_header_pairs(self, code: int, body: bytes, headers: list[tuple[str, str]]) -> None:
        self.send_response(code)
        for key, value in headers:
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle_market_auth(self, path: str) -> None:
        from fleet_server import fleet_admin_login, market_studio_login

        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        if path == "/_forge_auth/admin/start":
            code, headers, body = fleet_admin_login.start_login(self.headers)
            self._send_header_pairs(code, body, headers)
            return
        if path == "/_forge_auth/start":
            nonce = (query.get("nonce") or [""])[0].strip()
            code, headers, body = market_studio_login.start_redirect(nonce)
            self._send_raw_with_headers(code, body, headers)
            return
        data_dir = self._data_dir()
        if path == "/_forge_auth/complete":
            page_nonce = (query.get("nonce") or [""])[0].strip()
            code, headers, body = market_studio_login.sign_in_complete_page(page_nonce)
            self._send_raw_with_headers(code, body, headers)
            return
        if path == "/_forge_auth/handoff":
            handoff_nonce = (query.get("nonce") or [""])[0].strip()
            code, headers, body = market_studio_login.login_handoff_http(data_dir, handoff_nonce)
            self._send_raw_with_headers(code, body, headers)
            return
        ticket = (query.get("ticket") or [""])[0].strip()
        kind = fleet_admin_login.finish_kind(self.headers)
        if kind == "step":
            code, headers, body = fleet_admin_login.finish_step_up(
                data_dir, Path(self.server.db_path), ticket, self.headers
            )
            self._send_header_pairs(code, body, headers)
            return
        if kind == "admin":
            code, headers, body = fleet_admin_login.finish_admin_login(data_dir, ticket, self.headers)
            self._send_header_pairs(code, body, headers)
            return
        rec = app_gateway.load_gateway(data_dir, "market-studio") or {}
        machine = str(rec.get("upstream_bearer") or "").strip()
        login_nonce = (query.get("nonce") or [""])[0].strip() or market_studio_login.cookie_value(
            self.headers, market_studio_login.COOKIE_NONCE
        )
        code, headers, body = market_studio_login.finish_login(
            ticket, self.headers, machine, nonce=login_nonce, data_dir=data_dir
        )
        self._send_raw_with_headers(code, body, headers)

    def _fleet_bearer_ok(self) -> bool:
        exp = getattr(self.server, "expected_token", "") or ""
        if not str(exp).strip():
            return True
        auth = str(self.headers.get("Authorization") or "")
        m = re.match(r"Bearer\s+(.+)", auth, re.I)
        got = (m.group(1) if m else "").strip()
        return got == str(exp).strip()

    def _fleet_bearer_matched(self) -> bool:
        """True only when the request presents the configured Fleet admin bearer."""
        exp = getattr(self.server, "expected_token", "") or ""
        if not str(exp).strip():
            return False
        auth = str(self.headers.get("Authorization") or "")
        m = re.match(r"Bearer\s+(.+)", auth, re.I)
        got = (m.group(1) if m else "").strip()
        return got == str(exp).strip()

    def _cold_storage_caller_ok(self, path: str, method: str) -> bool:
        from fleet_server import cold_storage_gateway

        if cold_storage_gateway.cold_gateway_health_path(path) and method.upper() in {"GET", "HEAD"}:
            return True
        if not cold_storage_gateway.is_cold_gateway_path(path):
            return False
        if self._fleet_bearer_ok():
            return True
        return cold_storage_gateway.caller_has_authorization(self.headers)

    def _proxy_cold_host(self, method: str) -> bool:
        from fleet_server import cold_storage_gateway

        if not cold_storage_gateway.is_cold_host(self.headers):
            return False
        parsed = urlparse(self.path)
        body = b""
        if method in {"POST", "PUT", "PATCH", "DELETE"}:
            length = int(self.headers.get("Content-Length") or 0)
            if 0 < length <= app_gateway._MAX_PROXY_BODY:
                body = self.rfile.read(length)
        status, headers, payload = cold_storage_gateway.proxy_origin(
            method=method,
            path=parsed.path,
            query=parsed.query or "",
            headers=self.headers,
            body=body,
        )
        self._send_raw_with_headers(status, payload, headers)
        return True

    def _market_studio_caller_ok(self, path: str, method: str) -> bool:
        from fleet_server import market_studio_login

        if market_studio_login.is_market_gateway_admin_path(path, method):
            return False
        if not market_studio_login.is_market_gateway_path(path):
            return False
        if self._fleet_bearer_ok():
            return True
        if market_studio_login.market_user_credential(self.headers):
            return True
        if "/v1/app-gateways/market-studio/api/" in path:
            return False
        return method.upper() in {"GET", "HEAD", "OPTIONS"}

    def _auth_ok(self) -> bool:
        ga = getattr(self, "_guard_auth", None)
        if ga is not None and ga.ok:
            return True
        from fleet_server import fleet_admin_login

        data_dir = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
        if fleet_admin_login.session_email(data_dir, self.headers):
            return True
        if getattr(self.server, "loopback_bind_skips_auth", False):
            return True
        exp = getattr(self.server, "expected_token", "") or ""
        if not exp.strip():
            return True
        auth = str(self.headers.get("Authorization") or "")
        m = re.match(r"Bearer\s+(.+)", auth, re.I)
        got = (m.group(1) if m else "").strip()
        return got == exp.strip()

    def _peer_addr(self) -> str:
        if self.client_address:
            return f"{self.client_address[0]}:{self.client_address[1]}"
        return "127.0.0.1:0"

    def _v1_anonymous_allowed(self, path: str, method: str) -> bool:
        if path == "/v1/health" and method == "GET":
            return True
        return False

    def _v1_skip_guard(self, path: str) -> bool:
        if re.match(r"^/v1/jobs/[^/]+/workspace-worker-(progress|complete)$", path):
            return True
        return False

    def _send_db_audits(self, method: str, path: str, body: dict | None = None) -> None:
        if not self._auth_ok():
            self._send_unauthorized()
            return
        from fleet_server.db_audit import http as db_audit_http

        code, payload = db_audit_http.dispatch(
            method,
            path,
            data_dir=self._data_dir(),
            db_path=self.server.db_path,
            body=body,
            query=urlparse(self.path).query,
        )
        self._send(code, payload)

    def _apply_request_guard(self, method: str, path: str, body: bytes = b"") -> bool:
        from fleet_server import request_guard

        self._guard_auth = None
        self._health_mode = None
        dec = request_guard.evaluate(
            db_path=self.server.db_path,
            data_dir=Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve(),
            method=method,
            path=path,
            headers=self.headers,
            peer=self._peer_addr(),
            body=body,
            expected_token=str(getattr(self.server, "expected_token", "") or ""),
            loopback_skips_auth=bool(getattr(self.server, "loopback_bind_skips_auth", False)),
            listen_host=str(getattr(self.server, "listen_host", "127.0.0.1")),
        )
        if dec.delay_s > 0:
            time.sleep(dec.delay_s)
        if not dec.allow:
            self._send(dec.http_code, dec.body or {"ok": False, "error": "denied"})
            return False
        self._guard_auth = dec.auth
        if dec.body and dec.body.get("health_mode"):
            self._health_mode = str(dec.body["health_mode"])
        return True

    def _send_proxy_body(self, code: int, body: bytes, content_type: str) -> None:
        self._send_raw(code, body, content_type or "application/json")

    def _handle_remote_peers_get(self, path: str) -> bool:
        data_dir = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
        if path == "/v1/remote-peers":
            self._send(200, remote_peers.list_peers(data_dir))
            return True
        m_guard = re.match(r"^/v1/remote-peers/([^/]+)/admin/guardian$", path)
        if m_guard:
            peer_id = m_guard.group(1)
            code, body, ctype = remote_peers.proxy_get(data_dir, peer_id, "/v1/admin/guardian")
            self._send_proxy_body(code, body, ctype)
            return True
        m_dbaudit = re.match(r"^/v1/remote-peers/([^/]+)/admin/db-audits$", path)
        m_dbaudit_sub = re.match(r"^/v1/remote-peers/([^/]+)/admin/db-audits/(.+)$", path)
        if m_dbaudit or m_dbaudit_sub:
            match = m_dbaudit or m_dbaudit_sub
            peer_id = match.group(1)
            suffix = match.group(2).strip("/") if m_dbaudit_sub else ""
            upstream = "/v1/admin/db-audits" + (f"/{suffix}" if suffix else "")
            query = urlparse(self.path).query
            code, body, ctype = remote_peers.proxy_get(data_dir, peer_id, upstream, query=query)
            self._send_proxy_body(code, body, ctype)
            return True
        m_snap = re.match(r"^/v1/remote-peers/([^/]+)/snapshot$", path)
        if m_snap:
            peer_id = m_snap.group(1)
            query = urlparse(self.path).query
            code, body, ctype = remote_peers.proxy_get(
                data_dir, peer_id, "/v1/admin/snapshot", query=query
            )
            self._send_proxy_body(code, body, ctype)
            return True
        m_proc = re.match(r"^/v1/remote-peers/([^/]+)/processes$", path)
        if m_proc:
            peer_id = m_proc.group(1)
            query = urlparse(self.path).query
            code, body, ctype = remote_peers.proxy_get(
                data_dir, peer_id, "/v1/host/processes", query=query
            )
            self._send_proxy_body(code, body, ctype)
            return True
        m_tel = re.match(r"^/v1/remote-peers/([^/]+)/telemetry$", path)
        if m_tel:
            peer_id = m_tel.group(1)
            query = urlparse(self.path).query
            code, body, ctype = remote_peers.proxy_get(
                data_dir, peer_id, "/v1/telemetry", query=query
            )
            self._send_proxy_body(code, body, ctype)
            return True
        m_job = re.match(r"^/v1/remote-peers/([^/]+)/jobs/([^/]+)$", path)
        if m_job:
            peer_id = m_job.group(1)
            job_id = m_job.group(2)
            code, body, ctype = remote_peers.proxy_get(
                data_dir, peer_id, f"/v1/jobs/{job_id}"
            )
            self._send_proxy_body(code, body, ctype)
            return True
        m_ctypes = re.match(r"^/v1/remote-peers/([^/]+)/container-types$", path)
        if m_ctypes:
            peer_id = m_ctypes.group(1)
            query = urlparse(self.path).query
            code, body, ctype = remote_peers.proxy_get(
                data_dir, peer_id, "/v1/container-types", query=query
            )
            self._send_proxy_body(code, body, ctype)
            return True
        m_ctmpl = re.match(r"^/v1/remote-peers/([^/]+)/container-templates$", path)
        if m_ctmpl:
            peer_id = m_ctmpl.group(1)
            query = urlparse(self.path).query
            code, body, ctype = remote_peers.proxy_get(
                data_dir, peer_id, "/v1/container-templates", query=query
            )
            self._send_proxy_body(code, body, ctype)
            return True
        m_about = re.match(r"^/v1/remote-peers/([^/]+)/fleet-apps/([^/]+)/about$", path)
        if m_about:
            peer_id = m_about.group(1)
            app_id = m_about.group(2)
            code, body, ctype = remote_peers.proxy_get(
                data_dir, peer_id, f"/v1/fleet-apps/{app_id}/about"
            )
            self._send_proxy_body(code, body, ctype)
            return True
        m_cap = re.match(r"^/v1/remote-peers/([^/]+)/capacity$", path)
        if m_cap:
            peer_id = m_cap.group(1)
            code, body, ctype = remote_peers.proxy_get(data_dir, peer_id, "/v1/capacity")
            self._send_proxy_body(code, body, ctype)
            return
        m_cstats = re.match(r"^/v1/remote-peers/([^/]+)/container-stats$", path)
        if m_cstats:
            peer_id = m_cstats.group(1)
            query = urlparse(self.path).query
            code, body, ctype = remote_peers.proxy_get(
                data_dir,
                peer_id,
                "/v1/host/container-stats",
                query=query,
                timeout_s=remote_peers._PROXY_SLOW_TIMEOUT_S,
            )
            self._send_proxy_body(code, body, ctype)
            return
        m_cserv = re.match(r"^/v1/remote-peers/([^/]+)/container-services$", path)
        if m_cserv:
            peer_id = m_cserv.group(1)
            code, body, ctype = remote_peers.proxy_get(data_dir, peer_id, "/v1/container-services")
            self._send_proxy_body(code, body, ctype)
            return True
        m_eco_gates = re.match(r"^/v1/remote-peers/([^/]+)/admin/ecosystem-gates$", path)
        if m_eco_gates:
            peer_id = m_eco_gates.group(1)
            code, body, ctype = remote_peers.proxy_get(data_dir, peer_id, "/v1/admin/ecosystem-gates")
            self._send_proxy_body(code, body, ctype)
            return True
        m_up_status = re.match(r"^/v1/remote-peers/([^/]+)/admin/upgrade/status$", path)
        if m_up_status:
            peer_id = m_up_status.group(1)
            code, body, ctype = remote_peers.proxy_get(data_dir, peer_id, "/v1/admin/upgrade/status")
            self._send_proxy_body(code, body, ctype)
            return True
        m_profile = re.match(r"^/v1/remote-peers/([^/]+)/host/profile$", path)
        if m_profile:
            peer_id = m_profile.group(1)
            code, body, ctype = remote_peers.proxy_get(data_dir, peer_id, "/v1/host/profile")
            self._send_proxy_body(code, body, ctype)
            return True
        m_presence = re.match(r"^/v1/remote-peers/([^/]+)/presence$", path)
        if m_presence:
            peer_id = m_presence.group(1)
            code, body, ctype = remote_peers.proxy_get(data_dir, peer_id, "/v1/presence")
            self._send_proxy_body(code, body, ctype)
            return True
        m_events = re.match(r"^/v1/remote-peers/([^/]+)/admin/security/events$", path)
        if m_events:
            peer_id = m_events.group(1)
            query = urlparse(self.path).query
            code, body, ctype = remote_peers.proxy_get(
                data_dir, peer_id, "/v1/admin/security/events", query=query
            )
            self._send_proxy_body(code, body, ctype)
            return True
        m_clean_inv = re.match(r"^/v1/remote-peers/([^/]+)/admin/cleanup-inventory$", path)
        if m_clean_inv:
            peer_id = m_clean_inv.group(1)
            code, body, ctype = remote_peers.proxy_get(data_dir, peer_id, "/v1/admin/cleanup-inventory")
            self._send_proxy_body(code, body, ctype)
            return True
        m_links = re.match(r"^/v1/remote-peers/([^/]+)/mesh/links$", path)
        if m_links:
            peer_id = m_links.group(1)
            code, body, ctype = remote_peers.proxy_get(data_dir, peer_id, "/v1/mesh/links")
            self._send_proxy_body(code, body, ctype)
            return True
        m_ui = re.match(r"^/v1/remote-peers/([^/]+)/operator/ui-settings$", path)
        if m_ui:
            peer_id = m_ui.group(1)
            code, body, ctype = remote_peers.proxy_get(data_dir, peer_id, "/v1/operator/ui-settings")
            self._send_proxy_body(code, body, ctype)
            return True
        return False

    def _send(self, code: int, body: dict[str, Any]) -> None:
        data = _json_bytes(body)
        path = urlparse(self.path).path
        method = str(getattr(self, "command", "GET") or "GET")
        headers: dict[str, str] = {"Content-Type": "application/json"}
        ttl = edge_cache.resolve_ttl(
            method=method,
            path=path,
            status=code,
            data_dir=self._data_dir(),
        )
        edge_cache.apply_response_cache_headers(headers, ttl, path)
        self.send_response(code)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _edge_cache_put_auth(self, service_id: str) -> bool:
        if self._auth_ok():
            return True
        host = (self.client_address[0] or "").strip().lower()
        if host not in {"127.0.0.1", "::1"}:
            return False
        rec = app_gateway.load_gateway(self._data_dir(), service_id)
        if rec is None:
            return False
        token = str(rec.get("upstream_bearer") or "").strip()
        if not token:
            return False
        auth = str(self.headers.get("Authorization") or "").strip()
        return auth == f"Bearer {token}"

    def _browser_navigation(self) -> bool:
        """True when the request looks like a top-level document load (address bar), not fetch/XHR."""
        mode = (self.headers.get("Sec-Fetch-Mode") or "").lower()
        if mode == "navigate":
            return True
        dest = (self.headers.get("Sec-Fetch-Dest") or "").lower()
        return dest == "document"

    def _handle_pg_relay(self) -> None:
        import socket

        from fleet_server import pg_relay, pg_relay_ws

        data_dir = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
        if not pg_relay.is_enabled(data_dir):
            self._send(503, {"ok": False, "error": "relay_stopped"})
            return
        if not pg_relay_ws.is_websocket_upgrade(self.headers):
            self._send(426, {"ok": False, "error": "upgrade_required"})
            return
        if not pg_relay.secret_matches(data_dir, pg_relay.presented_secret(self.headers)):
            self._send(401, {"ok": False, "error": "unauthorized"})
            return
        key = str(self.headers.get("Sec-WebSocket-Key") or "").strip()
        if not key:
            self._send(400, {"ok": False, "error": "missing_websocket_key"})
            return
        host, port = pg_relay.pg_target()
        try:
            upstream = socket.create_connection((host, port), 5)
        except OSError as exc:
            self._send(503, {"ok": False, "error": "postgres_unreachable", "detail": str(exc)[:200]})
            return
        try:
            self.connection.sendall(pg_relay_ws.handshake_response(key))
            pg_relay_ws.bridge_websocket_to_tcp(self.connection, upstream, b"")
        finally:
            try:
                upstream.close()
            except OSError:
                pass
            self.close_connection = True

    def _send_unauthorized(self) -> None:
        if self._browser_navigation():
            html = (
                "<!DOCTYPE html><html><head><meta charset=\"utf-8\"/>"
                "<title>Fleet — sign in</title></head><body style=\"font-family:system-ui;padding:1.5rem;max-width:40rem\">"
                "<h1>Authorization required</h1>"
                "<p>This URL is a JSON API. Browsers do not send your Fleet bearer token here.</p>"
                "<p>Open the <strong>admin dashboard</strong> (works without a token when the server binds only to "
                "<code>127.0.0.1</code> / <code>localhost</code>):</p>"
                "<p><a href=\"/admin/\">/admin/</a></p>"
                "<p style=\"opacity:.75;font-size:.9rem\">API clients: send <code>Authorization: Bearer …</code> "
                "and <code>Accept: application/json</code>.</p>"
                "</body></html>"
            ).encode("utf-8")
            self._send_raw(401, html, "text/html; charset=utf-8")
            return
        self._send(401, {"ok": False, "error": "unauthorized"})

    def do_HEAD(self) -> None:
        if self._proxy_cold_host("HEAD"):
            return
        self.do_GET()

    def do_GET(self) -> None:
        if self._proxy_cold_host("GET"):
            return
        path = urlparse(self.path).path
        if path in {
            "/_forge_auth/start",
            "/_forge_auth/finish",
            "/_forge_auth/complete",
            "/_forge_auth/handoff",
            "/_forge_auth/admin/start",
        }:
            self._handle_market_auth(path)
            return
        if path == "/pg-relay":
            self._handle_pg_relay()
            return
        if path == "/admin":
            self.send_response(302)
            self.send_header("Location", "/admin/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path == "/admin/":
            from fleet_server import fleet_admin_login

            data_dir = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            if fleet_admin_login.requires_browser_login(self.headers) and not fleet_admin_login.session_email(
                data_dir, self.headers
            ):
                self.send_response(302)
                self.send_header("Location", "/_forge_auth/admin/start")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self._serve_admin_shell()
            return
        if path == "/admin/db-audits.js":
            try:
                audit_js = resources.files("fleet_server").joinpath("static/db-audits.js").read_bytes()
            except OSError:
                self._send_raw(404, b"", "text/plain; charset=utf-8")
                return
            self._send_raw(200, audit_js, "application/javascript; charset=utf-8")
            return
        if path == "/admin/db-schema-map.js":
            try:
                map_js = resources.files("fleet_server").joinpath("static/db-schema-map.js").read_bytes()
            except OSError:
                self._send_raw(404, b"", "text/plain; charset=utf-8")
                return
            self._send_raw(200, map_js, "application/javascript; charset=utf-8")
            return
        if path == "/admin/capacity.js":
            try:
                cap_js = resources.files("fleet_server").joinpath("static/capacity.js").read_bytes()
            except OSError:
                self._send_raw(404, b"", "text/plain; charset=utf-8")
                return
            self._send_raw(200, cap_js, "application/javascript; charset=utf-8")
            return
        if path == "/admin/cluster.js":
            try:
                cluster_js = resources.files("fleet_server").joinpath("static/cluster.js").read_bytes()
            except OSError:
                self._send_raw(404, b"", "text/plain; charset=utf-8")
                return
            self._send_raw(200, cluster_js, "application/javascript; charset=utf-8")
            return
        if path == "/admin/ecosystem-graph.js":
            try:
                graph_js = resources.files("fleet_server").joinpath("static/ecosystem-graph.js").read_bytes()
            except OSError:
                self._send_raw(404, b"", "text/plain; charset=utf-8")
                return
            self._send_raw(200, graph_js, "application/javascript; charset=utf-8")
            return
        if path == "/admin/performance-view.css":
            try:
                perf_css = resources.files("fleet_server").joinpath("static/performance-view.css").read_bytes()
            except OSError:
                self._send_raw(404, b"", "text/plain; charset=utf-8")
                return
            self._send_raw(200, perf_css, "text/css; charset=utf-8")
            return
        if path == "/admin/performance-view.js":
            try:
                perf_js = resources.files("fleet_server").joinpath("static/performance-view.js").read_bytes()
            except OSError:
                self._send_raw(404, b"", "text/plain; charset=utf-8")
                return
            self._send_raw(200, perf_js, "application/javascript; charset=utf-8")
            return
        if path == "/admin/benchmarks-view.js":
            try:
                bench_js = resources.files("fleet_server").joinpath("static/benchmarks-view.js").read_bytes()
            except OSError:
                self._send_raw(404, b"", "text/plain; charset=utf-8")
                return
            self._send_raw(200, bench_js, "application/javascript; charset=utf-8")
            return
        m_console = re.match(r"^/admin/(admin-console\.css|console-[a-z0-9-]+\.js)$", path)
        if m_console:
            name = m_console.group(1)
            try:
                data = resources.files("fleet_server").joinpath("static", name).read_bytes()
            except OSError:
                self._send_raw(404, b"", "text/plain; charset=utf-8")
                return
            ctype = "text/css; charset=utf-8" if name.endswith(".css") else "application/javascript; charset=utf-8"
            self._send_raw(200, data, ctype)
            return
        if path == "/admin/theme.css":
            self._serve_theme_css()
            return
        mks = re.match(r"^/admin/ks/(.+)$", path)
        if mks:
            self._serve_kitchensink_asset(mks.group(1))
            return
        mst = re.match(r"^/admin/static/(.+)$", path)
        if mst:
            self._serve_admin_packaged_static(mst.group(1))
            return
        mapp = re.match(r"^/admin/apps/([^/]+)/?$", path)
        if mapp:
            app_id = mapp.group(1)
            data_dir = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            rec = fleet_apps.load_installed_record(data_dir, app_id)
            if rec is None:
                self._send_raw(404, b"App not installed", "text/plain; charset=utf-8")
                return
            title = str(rec.get("title") or app_id)
            html_doc = fleet_apps.app_host_html(app_id, title)
            self._send_raw(200, html_doc.encode("utf-8"), "text/html; charset=utf-8")
            return
        mapp_docs_index = re.match(r"^/admin/apps/([^/]+)/docs/$", path)
        if not mapp_docs_index:
            mapp_docs_index = re.match(r"^/admin/apps/([^/]+)/docs$", path)
        if mapp_docs_index:
            app_id = mapp_docs_index.group(1)
            data_dir = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            rendered = fleet_apps.render_doc_html(data_dir, app_id, "index")
            if rendered is None:
                self._send_raw(404, b"Doc not found", "text/plain; charset=utf-8")
                return
            self._send_raw(200, rendered.encode("utf-8"), "text/html; charset=utf-8")
            return
        mapp_docs_slug = re.match(r"^/admin/apps/([^/]+)/docs/([^/]+)$", path)
        if mapp_docs_slug:
            app_id = mapp_docs_slug.group(1)
            slug = mapp_docs_slug.group(2)
            data_dir = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            rendered = fleet_apps.render_doc_html(data_dir, app_id, slug)
            if rendered is None:
                self._send_raw(404, b"Doc not found", "text/plain; charset=utf-8")
                return
            self._send_raw(200, rendered.encode("utf-8"), "text/html; charset=utf-8")
            return
        mapp_stream = re.match(r"^/admin/apps/([^/]+)/sessions/([^/]+)/stream$", path)
        if mapp_stream:
            app_id = mapp_stream.group(1)
            session_id = mapp_stream.group(2)
            data_dir = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            if fleet_apps.load_installed_record(data_dir, app_id) is None:
                self._send_raw(404, b"App not installed", "text/plain; charset=utf-8")
                return
            runtime = fleet_apps.read_app_runtime_config(data_dir, app_id)
            daemon_url = str(runtime.get("daemon_url") or "http://127.0.0.1:18770")
            html_doc = fleet_apps.session_stream_viewer_html(app_id, session_id, daemon_url)
            self._send_raw(200, html_doc.encode("utf-8"), "text/html; charset=utf-8")
            return
        mapp_snap = re.match(r"^/admin/apps/([^/]+)/surfaces/([^/]+)/snapshot\.jpg$", path)
        if mapp_snap:
            app_id = mapp_snap.group(1)
            surface_id = mapp_snap.group(2)
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query or "")
            cdp_url = (qs.get("cdp_url") or [""])[0]
            data_dir = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            code, body, ctype, extra_headers = fleet_apps.proxy_surface_snapshot(
                data_dir, app_id, surface_id, cdp_url
            )
            headers = {"Content-Type": ctype}
            headers.update(extra_headers)
            self._send_raw_with_headers(code, body, headers)
            return
        mb = re.match(r"^/v1/jobs/([^/]+)/workspace-worker-bundle$", path)
        if mb:
            jid = mb.group(1)
            tok = (self.headers.get("X-Workspace-Worker-Token") or "").strip()
            if not tok:
                self._send(401, {"ok": False, "error": "unauthorized"})
                return
            conn = store.connect(self.server.db_path)
            try:
                row, err = store.authenticate_workspace_worker_bridge(conn, jid, tok)
            finally:
                conn.close()
            if err == "not_found":
                self._send(404, {"ok": False, "error": "not_found"})
                return
            if err or row is None:
                code = 403 if err == "forbidden" else 401
                self._send(code, {"ok": False, "error": err or "unauthorized"})
                return
            meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
            bundle = meta.get("workspace_worker_bundle")
            if not isinstance(bundle, dict):
                self._send(
                    400,
                    {
                        "ok": False,
                        "error": "bundle_missing",
                        "detail": "meta.workspace_worker_bundle not set for this job",
                    },
                )
                return
            argv_b = bundle.get("argv")
            if not isinstance(argv_b, list) or not all(isinstance(x, str) for x in argv_b):
                self._send(
                    400,
                    {
                        "ok": False,
                        "error": "invalid_bundle",
                        "detail": "workspace_worker_bundle.argv must be list[str]",
                    },
                )
                return
            self._send(200, {"ok": True, "argv": argv_b, "cwd": str(bundle.get("cwd") or "")})
            return
        if path.startswith("/v1/"):
            if not self._apply_request_guard("GET", path, b""):
                return
        if path.startswith("/v1/") and not self._v1_anonymous_allowed(path, "GET"):
            if (
                not self._auth_ok()
                and not self._market_studio_caller_ok(path, "GET")
                and not self._cold_storage_caller_ok(path, "GET")
            ):
                self._send_unauthorized()
                return
        elif not path.startswith("/v1/"):
            if not self._auth_ok():
                self._send_unauthorized()
                return
        if self._handle_app_gateway("GET"):
            return
        if path.startswith("/v1/fleet-deployer"):
            from fleet_server.fleet_deployer.http import handle as deployer_handle

            if deployer_handle(self, "GET", path):
                return
        if path == "/v1/version":
            conn = store.connect(self.server.db_path)
            try:
                row = store.get_fleet_version_row(conn)
            finally:
                conn.close()
            self._send(
                200,
                versioning.version_api_payload(
                    db_schema_version=int(row["db_schema_version"]),
                    db_package_semver=str(row.get("package_semver") or "") or None,
                ),
            )
            return
        if path == "/v1/templates":
            self._send(200, templates_catalog.templates_payload())
            return
        if path == "/v1/lifecycle/stop-readiness":
            data_dir_l = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            payload = lifecycle.stop_readiness_payload(Path(self.server.db_path), data_dir_l)
            self._send(200, payload)
            return
        if path == "/v1/admin/upgrade/readiness":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            data_dir_l = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            from fleet_server import upgrade_coordinator

            self._send(
                200,
                upgrade_coordinator.aggregate_readiness(Path(self.server.db_path), data_dir_l),
            )
            return
        if path == "/v1/admin/upgrade/status":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            data_dir_l = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            self._send(200, upgrade_service.upgrade_status(data_dir_l))
            return
        if path == "/v1/admin/install-channel":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            data_dir_l = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            self._send(200, install_channel.install_channel_payload(data_dir_l))
            return
        if path == "/v1/health":
            health_mode = getattr(self, "_health_mode", None) or "minimal"
            ext = lifecycle.health_extensions()
            if health_mode == "minimal":
                ready = ext.get("ready", True)
                self._send(200 if ready else 503, {"ok": True, "service": "forge-fleet", "ready": ready})
                return
            token_set = bool(str(getattr(self.server, "expected_token", "") or "").strip())
            skip = bool(getattr(self.server, "loopback_bind_skips_auth", False))
            snap = host_stats.snapshot()
            mem = snap.get("memory") if isinstance(snap.get("memory"), dict) else {}
            mem_pct = mem.get("used_pct") if isinstance(mem, dict) else None
            cpu_pct = snap.get("cpu_usage_pct")
            conn = store.connect(self.server.db_path)
            try:
                vrow = store.get_fleet_version_row(conn)
                el: dict[str, Any] = {}
                data_dir_h = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
                orch_h = container_layout.orchestration_metrics_snapshot(data_dir_h, conn)
                try:
                    store.maybe_record_telemetry_sample(conn, self.server.db_path, snap, orch_h)
                except (OSError, RuntimeError, TypeError, ValueError, sqlite3.Error):
                    pass
                try:
                    el = store.get_energy_ledger(conn)
                except (OSError, RuntimeError, TypeError, ValueError, sqlite3.Error):
                    el = {}
            finally:
                conn.close()
            health_body = {
                "ok": True,
                "service": "forge-fleet",
                "auth_enforced": token_set and not skip,
                "version": {
                    "package_semver": versioning.package_semver(),
                    "db_schema_version": int(vrow["db_schema_version"]),
                    "template_lib_version": versioning.FLEET_TEMPLATE_LIB_VERSION,
                    "server_version": FleetHandler.server_version,
                },
                "host": {
                    "cpu_usage_pct": cpu_pct,
                    "memory_used_pct": mem_pct,
                    "loadavg_1m": (snap.get("loadavg") or [None])[0]
                    if isinstance(snap.get("loadavg"), list) and snap.get("loadavg")
                    else None,
                    "energy_ledger_kwh": el or None,
                },
            }
            health_body.update(ext)
            code = 200 if health_body.get("ready", True) else 503
            self._send(code, health_body)
            return
        if path == "/v1/host/processes":
            q = parse_qs(urlparse(self.path).query)
            lim_raw = (q.get("limit") or ["50"])[0].strip()
            sort_raw = (q.get("sort") or ["cpu"])[0].strip()
            try:
                lim = int(lim_raw)
            except (TypeError, ValueError):
                lim = 50
            self._send(200, host_processes.snapshot(limit=lim, sort=sort_raw))
            return
        if path == "/v1/host/container-stats":
            from fleet_server import host_container_stats

            q = parse_qs(urlparse(self.path).query)
            skip_cache = (q.get("refresh") or ["0"])[0].strip().lower() in {"1", "true", "yes"}
            body = host_container_stats.container_stats_payload(use_cache=not skip_cache)
            code = 200 if body.get("ok") else 503
            self._send(code, body)
            return
        if path == "/v1/capacity":
            data_dir_c = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            self._send(200, capacity.capacity_payload(data_dir_c))
            return
        if path == "/v1/mesh/capacity":
            data_dir_c = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            self._send(200, capacity.mesh_capacity(data_dir_c))
            return
        if path == "/v1/cluster":
            from fleet_server import cluster as fleet_cluster

            data_dir_c = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            q = parse_qs(urlparse(self.path).query)
            skip_cache = (q.get("refresh") or ["0"])[0].strip().lower() in {"1", "true", "yes"}
            self._send(
                200,
                fleet_cluster.cluster_payload(
                    data_dir_c,
                    use_cache=not skip_cache,
                    db_path=Path(self.server.db_path),
                ),
            )
            return
        if path == "/v1/presence":
            from fleet_server import presence

            conn = store.connect(self.server.db_path)
            try:
                self._send(200, presence.matrix(conn))
            finally:
                conn.close()
            return
        if path == "/v1/mesh/benchmarks/score":
            from fleet_server import fmsbench_runs

            data_dir_b = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            q = parse_qs(urlparse(self.path).query)
            baseline = (q.get("baseline") or [None])[0]
            include_raw = (q.get("include_snapshots") or ["0"])[0].strip().lower()
            include_snapshots = include_raw in {"1", "true", "yes", "on"}
            weights = (q.get("weights") or [None])[0]
            self._send(
                200,
                fmsbench_runs.performance_score_view(
                    data_dir_b,
                    baseline_peer_id=baseline,
                    include_snapshots=include_snapshots,
                    weight_csv=weights,
                ),
            )
            return
        if path == "/v1/mesh/benchmarks":
            from fleet_server import fmsbench_runs

            data_dir_b = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            self._send(200, fmsbench_runs.comparison(data_dir_b))
            return
        if path == "/v1/operator/ui-settings":
            data_dir = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            self._send(200, operator_ui_settings.get_settings(data_dir))
            return
        if path == "/v1/route-table":
            data_dir = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            peers = [
                remote_peers.get_peer(data_dir, str(p.get("id") or ""))
                for p in remote_peers.list_peers(data_dir).get("peers") or []
            ]
            self._send(200, route_table.public_payload(data_dir, [p for p in peers if p]))
            return
        if path == "/v1/route-hints":
            data_dir = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            peers = [
                remote_peers.get_peer(data_dir, str(p.get("id") or ""))
                for p in remote_peers.list_peers(data_dir).get("peers") or []
            ]
            self._send(200, route_table.route_hints_payload(data_dir, [p for p in peers if p]))
            return
        if path == "/v1/host/profile":
            from fleet_server import host_profile

            data_dir_p = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            q = parse_qs(urlparse(self.path).query)
            period = (q.get("period") or ["24h"])[0].strip() or "24h"
            self._send(200, host_profile.profile_payload(data_dir_p, Path(self.server.db_path), period=period))
            return
        if path == "/v1/host/link-probe":
            from fleet_server import host_profile

            data = host_profile.link_probe_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return
        if path == "/v1/mesh/links":
            from fleet_server import peer_links

            data_dir_p = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            self._send(200, peer_links.mesh_links_payload(Path(self.server.db_path), data_dir_p))
            return
        m_vis = re.match(r"^/v1/services/([^/]+)/vision$", path)
        if m_vis:
            from fleet_server import service_vision

            data_dir_p = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            out = service_vision.vision_payload(data_dir_p, Path(self.server.db_path), m_vis.group(1))
            self._send(200 if out.get("ok") else 404, out)
            return
        if path == "/v1/admin/security/events":
            from fleet_server import request_guard

            q = parse_qs(urlparse(self.path).query)
            try:
                period = float((q.get("period_sec") or ["3600"])[0])
            except (TypeError, ValueError):
                period = 3600.0
            self._send(200, request_guard.events_payload(self.server.db_path, period))
            return
        if path == "/v1/admin/security/blocks":
            from fleet_server import request_guard

            self._send(200, request_guard.blocks_payload(self.server.db_path))
            return
        if path == "/v1/admin/security/agent":
            from fleet_server import security_agent

            self._send(200, security_agent.status_payload(self.server.db_path))
            return
        if path == "/v1/auth/sessions":
            from fleet_server import fleet_sessions

            conn = store.connect(self.server.db_path)
            try:
                rows = fleet_sessions.list_sessions(conn)
            finally:
                conn.close()
            self._send(200, {"ok": True, "sessions": rows})
            return
        if self._handle_remote_peers_get(path):
            return
        if path == "/v1/admin/forge-llm-rollout-log":
            self._send(200, forge_llm_rollout.read_rollout_log())
            return
        if path == "/v1/admin/forge-market-studio-rollout-log":
            self._send(200, forge_market_studio_rollout.read_rollout_log())
            return
        if path == "/v1/admin/forge-market-studio-rollout-contract":
            self._send(200, forge_market_studio_rollout.rollout_contract_payload())
            return
        if path == "/v1/admin/forge-market-env":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            from fleet_server import forge_market_env

            self._send(200, forge_market_env.status())
            return
        if path == "/v1/admin/forge-market-dev-pg-relay":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            from fleet_server import pg_relay

            data_dir_p = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            self._send(200, pg_relay.status(data_dir_p))
            return
        if path == "/v1/admin/forge-market-dev-subset/status":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            _status_file = Path.home() / ".local" / "state" / "forge-fleet" / "dev-subset-status.json"
            if not _status_file.exists():
                self._send(404, {"ok": False, "error": "no_subset_job"})
            else:
                try:
                    self._send(200, json.loads(_status_file.read_text()))
                except Exception:
                    self._send(500, {"ok": False, "error": "status_read_error"})
            return
        if path == "/v1/admin/forge-market-pattern-rollups-backfill-log":
            self._send(200, forge_market_pattern_rollups_backfill.read_backfill_log())
            return
        m_rollout_status = re.match(r"^/v1/managed-services/([^/]+)/maintenance-status$", path)
        if m_rollout_status:
            self._send(200, rollout_status.read_rollout_status(m_rollout_status.group(1)))
            return
        m_rollout_log = re.match(r"^/v1/managed-services/([^/]+)/rollout-log$", path)
        if m_rollout_log:
            self._send(200, rollout_status.read_rollout_log(m_rollout_log.group(1)))
            return
        if path.startswith("/v1/admin/app-deployments/"):
            from fleet_server import app_deployments

            sid = path[len("/v1/admin/app-deployments/") :].strip("/")
            data_dir_p = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            out = app_deployments.get_app_deployment(data_dir_p, sid)
            code = 200 if out.get("ok") else 404
            self._send(code, out)
            return
        if self._handle_environments("GET"):
            return
        if self._handle_flows("GET"):
            return
        if path == "/v1/admin/cleanup-inventory":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            out = fleet_cleanup.inventory(self._data_dir(), self.server.db_path)
            self._send(200, out)
            return
        if path == "/v1/admin/storage-report":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            from fleet_server.storage_report import storage_report

            self._send(200, storage_report(self._data_dir(), self.server.db_path))
            return
        if path == "/v1/admin/guardian" or path.startswith("/v1/admin/guardian/"):
            if not self._auth_ok():
                self._send_unauthorized()
                return
            from fleet_server import guardian_proxy

            code, raw, ctype = guardian_proxy.forward("GET", path, None)
            self._send_proxy_body(code, raw, ctype)
            return
        if path == "/v1/admin/space":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            out = space_guardian.space_status(self._data_dir(), self.server.db_path)
            self._send(200, out)
            return
        if path == "/v1/admin/db-audits":
            self._send_db_audits("GET", path)
            return
        if path == "/v1/admin/db-audits/targets":
            self._send_db_audits("GET", path)
            return
        if path == "/v1/admin/db-audits/runs":
            self._send_db_audits("GET", path)
            return
        if path == "/v1/admin/db-audits/findings":
            self._send_db_audits("GET", path)
            return
        if path == "/v1/admin/db-audits/catalog" or re.match(r"^/v1/admin/db-audits/(schemas|schemas/diff|ai)$", path):
            self._send_db_audits("GET", path)
            return
        if re.match(r"^/v1/admin/db-audits/runs/([^/]+)/export$", path):
            self._send_db_audits("GET", path)
            return
        if re.match(r"^/v1/admin/db-audits/runs/([^/]+)$", path):
            self._send_db_audits("GET", path)
            return
        if path == "/v1/admin/cursor-cli/status":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            self._send(200, agentic_dev_job.cursor_cli_status())
            return
        if path == "/v1/admin/ecosystem-gates":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            from fleet_server import ecosystem_gates

            payload = ecosystem_gates.status()
            self._send(200 if payload.get("ok") else 404, payload)
            return
        temp_result = re.match(r"^/v1/admin/temp-jobs/([^/]+)/result$", path)
        temp_status = re.match(r"^/v1/admin/temp-jobs/([^/]+)$", path)
        if temp_result or temp_status:
            if not self._auth_ok():
                self._send_unauthorized()
                return
            from fleet_server import temp_jobs

            job_id = (temp_result or temp_status).group(1)
            payload = temp_jobs.result(Path(self.server.db_path), job_id) if temp_result else temp_jobs.status(Path(self.server.db_path), job_id)
            http = int(payload.pop("http"))
            self._send(http, payload)
            return
        if path == "/v1/admin/git-identity":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            out = agentic_dev_job.git_identity()
            self._send(200 if out.get("ok") else 400, out)
            return
        if path == "/v1/admin/agentic-dev/capacity":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            self._send(200, agentic_dev_job.local_capacity(Path(self.server.db_path)))
            return
        if path == "/v1/admin/agentic-dev/pending-credentials":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            self._send(200, agentic_dev_job.list_pending_credentials(Path(self.server.db_path)))
            return
        if path == "/v1/admin/forge-agents-roadrunner-rollout-log":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            from fleet_server import forge_agents_rollout

            self._send(200, forge_agents_rollout.status(self._data_dir()))
            return
        m_adt = re.match(r"^/v1/admin/agentic-dev-task/([^/]+)$", path)
        if m_adt:
            if not self._auth_ok():
                self._send_unauthorized()
                return
            result = agentic_dev_job.get(Path(self.server.db_path), m_adt.group(1))
            http = int(result.pop("http"))
            self._send(http, result)
            return
        if path == "/v1/admin/memory":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            out = memory_guardian.memory_status(self._data_dir(), self.server.db_path)
            self._send(200, out)
            return
        if path == "/v1/admin/capacity/policy":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            self._send(200, {"ok": True, "policy": capacity_policy.load_policy(self._data_dir())})
            return
        if path == "/v1/admin/snapshot":
            conn = store.connect(self.server.db_path)
            try:
                by_status = store.count_jobs_by_status(conn)
                qsnap = parse_qs(urlparse(self.path).query)

                def _snap_int(name: str, default: int, lo: int, hi: int) -> int:
                    raw = (qsnap.get(name) or [str(default)])[0].strip()
                    try:
                        v = int(raw)
                    except (TypeError, ValueError):
                        v = default
                    return max(lo, min(hi, v))

                jobs_limit = _snap_int("jobs_limit", 10, 1, 50)
                jobs_offset = _snap_int("jobs_offset", 0, 0, 500_000)
                jobs_total = store.count_jobs(conn)
                if jobs_total > 0:
                    max_off = max(0, ((jobs_total - 1) // jobs_limit) * jobs_limit)
                    jobs_offset = min(jobs_offset, max_off)
                else:
                    jobs_offset = 0
                recent = store.list_jobs_summary(conn, limit=jobs_limit, offset=jobs_offset)
                core_s = store.sum_accounted_core_seconds(conn)
                vrow = store.get_fleet_version_row(conn)
                token_set = bool(str(getattr(self.server, "expected_token", "") or "").strip())
                skip = bool(getattr(self.server, "loopback_bind_skips_auth", False))
                fleet_epoch = float(getattr(self.server, "fleet_started_epoch", time.time()))
                total_jobs = sum(int(n) for n in by_status.values()) if by_status else 0
                forge_console = str(os.environ.get("FLEET_FORGE_CONSOLE_URL") or "").strip().rstrip("/")
                data_dir = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
                container_layout.ensure_layout(data_dir)
                types_doc = container_layout.load_types(data_dir)
                llm_root_hint = str(os.environ.get("FLEET_FORGE_LLM_ROOT") or "").strip()
                integrations: dict[str, Any] = {
                    "forge_console_url": forge_console or None,
                    "suggested_forge_llm_compose_root": llm_root_hint or None,
                    "container_layout": container_layout.layout_paths_payload(data_dir),
                    "container_types_version": types_doc.get("version"),
                    "forge_llm_services": container_layout.services_status_snapshot(
                        data_dir,
                        fleet_started_epoch=fleet_epoch,
                    ),
                }
                orch_snap = container_layout.orchestration_metrics_snapshot(data_dir, conn)
                integrations["orchestration"] = orch_snap
                try:
                    from fleet_server import environment_stats

                    integrations["environment_telemetry"] = environment_stats.environment_telemetry_snapshot(
                        data_dir
                    )
                except (OSError, RuntimeError, TypeError, ValueError, subprocess.SubprocessError):
                    integrations["environment_telemetry"] = []
                host_snap = host_stats.snapshot()
                host_snap["thermal_llm_advisory"] = thermal_llm_policy.build(host_snap)
                body: dict[str, Any] = {
                    "ok": True,
                    "meta": {
                        "auth_enforced": token_set and not skip,
                        "server_version": FleetHandler.server_version,
                        "fleet_data_dir": str(getattr(self.server, "fleet_data_dir", "") or ""),
                        "sqlite_path": str(self.server.db_path),
                        "listen_host": str(getattr(self.server, "listen_host", "") or ""),
                        "jobs_total": total_jobs,
                        "version": {
                            "package_semver": versioning.package_semver(),
                            "db_recorded_package_semver": str(vrow.get("package_semver") or ""),
                            "db_schema_version": int(vrow["db_schema_version"]),
                            "template_lib_version": versioning.FLEET_TEMPLATE_LIB_VERSION,
                            "git_sha": versioning.git_sha_short() or None,
                        },
                        "rollout_contract": forge_market_studio_rollout.ROLLOUT_CONTRACT,
                        "forge_market_studio_rollout_contract": forge_market_studio_rollout.rollout_contract_payload(),
                        "integrations": integrations,
                    },
                    "host": host_snap,
                    "node": {
                        "fleet_started_utc": getattr(self.server, "fleet_started_utc", ""),
                        "fleet_started_epoch": fleet_epoch,
                        "fleet_uptime_s": round(time.time() - fleet_epoch, 3),
                        "core_hours_1c": round(core_s / 3600.0, 5),
                        "core_seconds_1c": round(core_s, 3),
                    },
                    "jobs_by_status": by_status,
                    "jobs_recent": recent,
                    "jobs_recent_total": jobs_total,
                    "jobs_recent_limit": jobs_limit,
                    "jobs_recent_offset": jobs_offset,
                    "active_workers": runner.list_active_workers(self.server.db_path),
                }
                try:
                    store.maybe_record_telemetry_sample(conn, self.server.db_path, host_snap, orch_snap)
                except (OSError, RuntimeError, TypeError, ValueError, sqlite3.Error):
                    pass
                try:
                    body["meta"]["energy_ledger_kwh"] = store.get_energy_ledger(conn)
                except (OSError, RuntimeError, TypeError, ValueError, sqlite3.Error):
                    body["meta"]["energy_ledger_kwh"] = None
                try:
                    body["meta"]["cooldown_summary"] = store.cooldown_summary_presets(conn)
                except (OSError, RuntimeError, TypeError, ValueError, sqlite3.Error):
                    body["meta"]["cooldown_summary"] = {}
                body["meta"]["self_update"] = self_update.self_update_meta(self._repo_root())
                try:
                    body["meta"]["space"] = space_guardian.space_meta_summary(data_dir, self.server.db_path)
                except (OSError, RuntimeError, TypeError, ValueError):
                    body["meta"]["space"] = {"ok": False}
                try:
                    body["meta"]["memory"] = memory_guardian.memory_meta_summary(data_dir, self.server.db_path)
                except (OSError, RuntimeError, TypeError, ValueError):
                    body["meta"]["memory"] = {"ok": False}
                body["apps"] = fleet_apps.snapshot_apps(data_dir)
                self._send(200, body)
            finally:
                conn.close()
            return
        if path == "/v1/cooldown-summary":
            q = parse_qs(urlparse(self.path).query)
            period_raw = (q.get("period") or [""])[0].strip()
            if not period_raw:
                self._send(
                    400,
                    {
                        "ok": False,
                        "error": "bad_request",
                        "detail": "Missing required query parameter period.",
                        "periods": list(telemetry_periods.ALL_PERIODS),
                        "aliases": dict(telemetry_periods.PERIOD_ALIASES),
                    },
                )
                return
            conn = store.connect(self.server.db_path)
            try:
                try:
                    payload = store.cooldown_summary_payload(conn, period=period_raw)
                except ValueError as ex:
                    self._send(
                        400,
                        {
                            "ok": False,
                            "error": "bad_request",
                            "detail": str(ex),
                            "periods": list(telemetry_periods.ALL_PERIODS),
                            "aliases": dict(telemetry_periods.PERIOD_ALIASES),
                        },
                    )
                    return
                self._send(200, payload)
            finally:
                conn.close()
            return
        if path == "/v1/telemetry":
            q = parse_qs(urlparse(self.path).query)
            period_raw = (q.get("period") or [""])[0].strip()
            if not period_raw:
                self._send(
                    400,
                    {
                        "ok": False,
                        "error": "bad_request",
                        "detail": "Missing required query parameter period.",
                        "periods": list(telemetry_periods.ALL_PERIODS),
                        "aliases": dict(telemetry_periods.PERIOD_ALIASES),
                    },
                )
                return
            try:
                lim_raw = (q.get("limit") or ["200000"])[0]
                limit = int(lim_raw)
            except (ValueError, IndexError):
                limit = 200_000
            fmt = (q.get("format") or ["samples"])[0].strip().lower()
            conn = store.connect(self.server.db_path)
            try:
                try:
                    telemetry_rollup.maybe_run_telemetry_rollup(conn, self.server.db_path)
                except (sqlite3.Error, TypeError, ValueError):
                    pass
                t_min, t_max, _n = store.telemetry_time_bounds(conn)
                period_key = telemetry_periods.PERIOD_ALIASES.get(period_raw, period_raw)
                try:
                    t0, t1 = telemetry_periods.resolve_period_window(
                        period_key,
                        first_sample_ts=t_min,
                    )
                except ValueError as ex:
                    self._send(
                        400,
                        {
                            "ok": False,
                            "error": "bad_request",
                            "detail": str(ex),
                            "periods": list(telemetry_periods.ALL_PERIODS),
                            "aliases": dict(telemetry_periods.PERIOD_ALIASES),
                        },
                    )
                    return
                if fmt == "buckets":
                    buckets, bucket_ms, bucket_source = telemetry_rollup.chart_buckets_for_period(
                        conn, period_key=period_key, t0=t0, t1=t1
                    )
                    try:
                        el = store.get_energy_ledger(conn)
                    except (OSError, RuntimeError, TypeError, ValueError, sqlite3.Error):
                        el = None
                    self._send(
                        200,
                        {
                            "ok": True,
                            "format": "buckets",
                            "period": period_key,
                            "period_requested": period_raw,
                            "timezone": "UTC",
                            "window": {"start_epoch": t0, "end_epoch": t1},
                            "buckets": buckets,
                            "bucket_ms": bucket_ms,
                            "bucket_source": bucket_source,
                            "count": len(buckets),
                            "truncated": False,
                            "store_bounds": {"first_ts": t_min, "last_ts": t_max},
                            "rollup": telemetry_rollup.rollup_state_public(conn),
                            "energy_ledger_kwh": el,
                        },
                    )
                    return
                rows, truncated = store.list_telemetry_samples(conn, t0=t0, t1=t1, limit=limit)
                try:
                    el = store.get_energy_ledger(conn)
                except (OSError, RuntimeError, TypeError, ValueError, sqlite3.Error):
                    el = None
                self._send(
                    200,
                    {
                        "ok": True,
                        "period": period_key,
                        "period_requested": period_raw,
                        "timezone": "UTC",
                        "window": {"start_epoch": t0, "end_epoch": t1},
                        "samples": rows,
                        "count": len(rows),
                        "truncated": truncated,
                        "store_bounds": {"first_ts": t_min, "last_ts": t_max},
                        "energy_ledger_kwh": el,
                    },
                )
            finally:
                conn.close()
            return
        data_dir = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
        container_layout.ensure_layout(data_dir)
        if path == "/v1/container-templates/status":
            self._send(200, container_templates.status_api_payload(data_dir))
            return
        if path == "/v1/container-templates":
            self._send(200, container_templates.templates_api_payload(data_dir))
            return
        if path == "/v1/container-templates/resolve":
            q = parse_qs(urlparse(self.path).query)
            raw_req = q.get("requirements") or []
            ids: list[str] = []
            for part in raw_req:
                if not part:
                    continue
                ids.extend([x.strip().lower() for x in str(part).split(",") if x.strip()])
            build_if_missing = container_templates.parse_build_if_missing_query(q)
            payload = container_templates.resolve_api_payload(
                data_dir, ids, build_if_missing=build_if_missing
            )
            code = 200 if payload.get("ok") else 400
            self._send(code, payload)
            return
        if path == "/v1/container-types":
            self._send(200, container_layout.types_api_payload(data_dir))
            return
        if path == "/v1/container-services":
            rows: list[dict[str, Any]] = []
            for rec in container_layout.list_service_records(data_dir):
                row = dict(rec)
                _rec_ok, _err = _managed_compose_record(rec, data_dir)
                if _rec_ok is not None:
                    row["status"] = _compose_status_for_record(rec)
                rows.append(row)
            self._send(
                200,
                {"ok": True, "services": rows, "paths": container_layout.layout_paths_payload(data_dir)},
            )
            return
        mcs = re.match(r"^/v1/container-services/([^/]+)$", path)
        if mcs:
            sid = mcs.group(1)
            rec = container_layout.read_service(data_dir, sid)
            if rec is None:
                self._send(404, {"ok": False, "error": "not_found"})
                return
            out = dict(rec)
            _rec_ok, _err = _managed_compose_record(rec, data_dir)
            if _rec_ok is not None:
                out["status"] = _compose_status_for_record(rec)
            self._send(200, {"ok": True, "service": out, "paths": container_layout.layout_paths_payload(data_dir)})
            return
        if path == "/v1/services/forge-llm":
            sid = container_layout.pick_primary_forge_llm_service_id(data_dir)
            if sid is None:
                self._send(
                    200,
                    {
                        "ok": True,
                        "configured": False,
                        "detail": "No forge_llm service under etc/services/. Use POST /v1/container-services or set FLEET_FORGE_LLM_ROOT for auto-migration.",
                    },
                )
                return
            rec = container_layout.read_service(data_dir, sid)
            if rec is None:
                self._send(500, {"ok": False, "error": "service_missing"})
                return
            st = forge_llm_service.status_for_record(rec)
            self._send(200, {**st, "configured": True, "legacy_endpoint": True}            )
            return
        if path == "/v1/services/forge-llm/catalog":
            sid = container_layout.pick_primary_forge_llm_service_id(data_dir)
            if sid is None:
                self._send(
                    200,
                    {
                        "ok": True,
                        "configured": False,
                        "detail": "No forge_llm service under etc/services/. Use POST /v1/container-services or set FLEET_FORGE_LLM_ROOT for auto-migration.",
                    },
                )
                return
            rec = container_layout.read_service(data_dir, sid)
            if rec is None:
                self._send(500, {"ok": False, "error": "service_missing"})
                return
            root = Path(str(rec.get("compose_root") or "")).resolve()
            rel = list(rec.get("compose_files") or [])
            if not rel:
                rel = forge_llm_service.resolve_compose_files(root, [])
            rows, _err = forge_llm_service.compose_ps(root, rel)
            gw = forge_llm_service.gateway_host_port_from_compose_ps(rows)
            if not gw or not gw.get("host_port"):
                self._send(
                    503,
                    {
                        "ok": False,
                        "error": "gateway_not_published",
                        "detail": "forge-gateway is not running or has no published host port.",
                        "service_id": sid,
                    },
                )
                return
            catalog, cat_err = forge_llm_service.fetch_gateway_catalog_detailed(
                int(gw["host_port"]), compose_root=root
            )
            if catalog is None:
                # 503 (not 502): Cloudflare replaces origin 502 bodies with its own page.
                self._send(
                    503,
                    {
                        "ok": False,
                        "error": "catalog_unavailable",
                        "detail": f"Could not fetch GET /v1/llm/catalog from forge-gateway: {cat_err or 'unknown'}",
                        "gateway_publish": gw,
                        "service_id": sid,
                    },
                )
                return
            self._send(
                200,
                {
                    "ok": True,
                    "configured": True,
                    "service_id": sid,
                    "gateway_publish": gw,
                    "catalog": catalog,
                },
            )
            return
        if path == "/v1/fleet-apps/catalog":
            data_dir = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            q = parse_qs(urlparse(self.path).query)
            catalog_url = (q.get("catalog_url") or [""])[0].strip() or None
            try:
                doc = fleet_apps.fetch_remote_catalog(catalog_url)
            except ValueError as ex:
                self._send(502, {"ok": False, "error": str(ex)[:800]})
                return
            self._send(200, {"ok": True, "catalog": fleet_apps.catalog_public_view(doc)})
            return
        mfa_about = re.match(r"^/v1/fleet-apps/([^/]+)/about$", path)
        if mfa_about:
            app_id = mfa_about.group(1)
            data_dir = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            try:
                payload = fleet_apps.app_about(data_dir, app_id)
            except ValueError as ex:
                code = 404 if "not_installed" in str(ex) else 400
                self._send(code, {"ok": False, "error": str(ex)[:800]})
                return
            self._send(200, {"ok": True, **payload})
            return
        if path == "/v1/fleet-apps/installed":
            data_dir = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            self._send(200, {"ok": True, "apps": fleet_apps.list_installed(data_dir)})
            return
        mfa_ui = re.match(r"^/v1/fleet-apps/([^/]+)/ui$", path)
        if mfa_ui:
            app_id = mfa_ui.group(1)
            data_dir = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            try:
                spec = fleet_apps.get_ui_spec(data_dir, app_id)
            except ValueError as ex:
                code = 404 if "not_installed" in str(ex) else 400
                self._send(code, {"ok": False, "error": str(ex)[:800]})
                return
            self._send(200, {"ok": True, "ui": spec})
            return
        mfa_data = re.match(r"^/v1/fleet-apps/([^/]+)/data/([^/]+)$", path)
        if mfa_data:
            app_id = mfa_data.group(1)
            binding = mfa_data.group(2)
            data_dir = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            try:
                payload = fleet_apps.call_data_handler(data_dir, app_id, binding)
            except ValueError as ex:
                code = 404 if "not_installed" in str(ex) or "unknown" in str(ex) else 400
                self._send(code, {"ok": False, "error": str(ex)[:800]})
                return
            if isinstance(payload, dict):
                out = dict(payload)
                out.setdefault("ok", True)
                self._send(200, out)
            else:
                self._send(200, {"ok": True, "data": payload})
            return
        m_mig = re.match(r"^/v1/migrations/([^/]+)$", path)
        if m_mig:
            mid = m_mig.group(1)
            conn = store.connect(self.server.db_path)
            try:
                row = store.get_migration(conn, mid)
            finally:
                conn.close()
            if row is None:
                self._send(404, {"ok": False, "error": "not_found"})
                return
            payload = fleet_migrations.public_migration_payload(row)
            payload["ok"] = True
            self._send(200, payload)
            return
        m = re.match(r"^/v1/jobs/([^/]+)$", path)
        if m:
            jid = m.group(1)
            conn = store.connect(self.server.db_path)
            try:
                row = store.get_job(conn, jid)
            finally:
                conn.close()
            if row is None:
                self._send(404, {"ok": False, "error": "not_found"})
                return
            meta_out = dict(row.get("meta") or {}) if isinstance(row.get("meta"), dict) else {}
            if "workspace_worker_token" in meta_out:
                meta_out["workspace_worker_token"] = ""
            self._send(
                200,
                {
                    "ok": True,
                    "id": row["id"],
                    "kind": row.get("kind"),
                    "status": row["status"],
                    "session_id": row.get("session_id") or "",
                    "argv": row.get("argv") if isinstance(row.get("argv"), list) else [],
                    "meta": meta_out,
                    "stdout": row.get("stdout") or "",
                    "stderr": row.get("stderr") or "",
                    "exit_code": row.get("exit_code"),
                    "container_id": row.get("container_id"),
                    "created": row.get("created"),
                    "updated": row.get("updated"),
                    "worker_progress": row.get("worker_progress")
                    if isinstance(row.get("worker_progress"), dict)
                    else None,
                    "worker_result": row.get("worker_result")
                    if isinstance(row.get("worker_result"), dict)
                    else None,
                },
            )
            return
        self._send(404, {"ok": False, "error": "not_found"})

    def do_OPTIONS(self) -> None:
        if self._proxy_cold_host("OPTIONS"):
            return
        path = urlparse(self.path).path
        if (
            not self._auth_ok()
            and not self._market_studio_caller_ok(path, "OPTIONS")
            and not self._cold_storage_caller_ok(path, "OPTIONS")
        ):
            self._send_unauthorized()
            return
        if self._handle_app_gateway("OPTIONS"):
            return
        self._send(404, {"ok": False, "error": "not_found"})

    def do_POST(self) -> None:
        if self._proxy_cold_host("POST"):
            return
        path = urlparse(self.path).path
        if path.startswith("/v1/app-gateways"):
            if (
                not self._auth_ok()
                and not self._market_studio_caller_ok(path, "POST")
                and not self._cold_storage_caller_ok(path, "POST")
            ):
                self._send_unauthorized()
                return
            if self._handle_app_gateway("POST"):
                return
        if path == "/v1/fleet-apps/install-local":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            data_dir_p = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            sha_hdr = (self.headers.get("X-Fleet-App-Sha256") or "").strip() or None
            blob = self._read_binary_body(fleet_apps._max_package_bytes())
            if not blob:
                self._send(400, {"ok": False, "error": "empty_body"})
                return
            try:
                rec = fleet_apps.install_package_bytes(data_dir_p, blob, expected_sha256=sha_hdr)
            except ValueError as ex:
                self._send(400, {"ok": False, "error": str(ex)[:800]})
                return
            self._send(200, {"ok": True, **rec})
            return
        if path == "/v1/presence/aggregate":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            from fleet_server import presence

            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > 262_144:
                self._send(400, {"ok": False, "error": "bad_length"})
                return
            raw_agg = self.rfile.read(length)
            gzipped = (self.headers.get("Content-Encoding") or "").lower().strip() == "gzip"
            try:
                doc = presence.decode_aggregate(raw_agg, gzipped=gzipped)
                items = doc.get("items") if isinstance(doc.get("items"), list) else []
                conn = store.connect(self.server.db_path)
                try:
                    out = presence.replace_aggregate(conn, str(doc.get("node_id") or ""), items)
                    conn.commit()
                finally:
                    conn.close()
            except (ValueError, json.JSONDecodeError, OSError, gzip.BadGzipFile) as ex:
                self._send(400, {"ok": False, "error": str(ex)[:200]})
                return
            self._send(200, out)
            return
        body: dict[str, Any] = {}
        if self._v1_skip_guard(path):
            body = self._read_json()
        elif path.startswith("/v1/"):
            length = int(self.headers.get("Content-Length") or 0)
            if length > 2_097_152:
                self._send(413, {"ok": False, "error": "body_too_large"})
                return
            raw_post = self.rfile.read(length) if length > 0 else b""
            if not self._apply_request_guard("POST", path, raw_post):
                return
            if raw_post.strip():
                try:
                    body = json.loads(raw_post.decode("utf-8"))
                except json.JSONDecodeError:
                    self._send(400, {"ok": False, "error": "invalid_json"})
                    return
        else:
            body = self._read_json()
        if path.startswith("/v1/fleet-deployer"):
            from fleet_server.fleet_deployer.http import handle as deployer_handle

            if deployer_handle(self, "POST", path, body if isinstance(body, dict) else {}):
                return
        m_br = re.match(r"^/v1/jobs/([^/]+)/workspace-worker-(progress|complete)$", path)
        if m_br:
            jid = m_br.group(1)
            kind = m_br.group(2)
            tok = (self.headers.get("X-Workspace-Worker-Token") or "").strip()
            if not tok:
                self._send(401, {"ok": False, "error": "unauthorized"})
                return
            conn = store.connect(self.server.db_path)
            try:
                row, err = store.authenticate_workspace_worker_bridge(conn, jid, tok)
                if err == "not_found":
                    self._send(404, {"ok": False, "error": "not_found"})
                    return
                if err or row is None:
                    code = 403 if err == "forbidden" else 401
                    self._send(code, {"ok": False, "error": err or "unauthorized"})
                    return
                if kind == "progress":
                    store.merge_worker_progress(conn, jid, body)
                else:
                    store.set_worker_result(conn, jid, body)
            except ValueError:
                self._send(404, {"ok": False, "error": "not_found"})
                return
            finally:
                conn.close()
            self._send(200, {"ok": True})
            return
        if path == "/v1/admin/db-audits/targets":
            self._send_db_audits("POST", path, body if isinstance(body, dict) else {})
            return
        if path == "/v1/admin/db-audits/runs":
            self._send_db_audits("POST", path, body if isinstance(body, dict) else {})
            return
        if path == "/v1/admin/db-audits/collect" or re.match(
            r"^/v1/admin/db-audits/(schemas/approve|ai/settings|ai/reviews)$", path
        ):
            self._send_db_audits("POST", path, body if isinstance(body, dict) else {})
            return
        if re.match(r"^/v1/admin/db-audits/runs/([^/]+)/cancel$", path):
            self._send_db_audits("POST", path, body if isinstance(body, dict) else {})
            return
        if re.match(r"^/v1/admin/db-audits/findings/([^/]+)/disposition$", path):
            self._send_db_audits("POST", path, body if isinstance(body, dict) else {})
            return
        if path.startswith("/v1/") and not self._v1_skip_guard(path):
            if not self._auth_ok():
                self._send_unauthorized()
                return
        elif not path.startswith("/v1/"):
            if not self._auth_ok():
                self._send_unauthorized()
                return
        if path == "/v1/presence/heartbeat":
            from fleet_server import presence

            try:
                item = presence.normalize_item(body if isinstance(body, dict) else {})
            except ValueError as ex:
                self._send(400, {"ok": False, "error": str(ex)})
                return
            conn = store.connect(self.server.db_path)
            try:
                presence.upsert_local(conn, item)
                conn.commit()
            finally:
                conn.close()
            self._send(200, {"ok": True, "id": item["instance_id"]})
            return
        if path == "/v1/admin/step-up":
            from fleet_server import fleet_admin_login

            data_dir = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            code, payload, cookies = fleet_admin_login.create_challenge(
                data_dir, self.headers, body if isinstance(body, dict) else {}
            )
            raw = json.dumps(payload).encode("utf-8")
            headers = [("Content-Type", "application/json"), ("Cache-Control", "no-store"), *cookies]
            self._send_header_pairs(code, raw, headers)
            return
        if path == "/v1/auth/session":
            from fleet_server import fleet_sessions, request_guard

            ga = getattr(self, "_guard_auth", None)
            scopes = sorted(ga.scopes) if ga and ga.ok else ["admin"]
            conn = store.connect(self.server.db_path)
            try:
                out = fleet_sessions.mint_session(
                    conn,
                    scopes=scopes,
                    source=request_guard.client_source(self.headers, self._peer_addr()),
                    user_agent=str(self.headers.get("User-Agent") or ""),
                    token_id=ga.token_id if ga else None,
                )
            finally:
                conn.close()
            self._send(200, out)
            return
        if path == "/v1/admin/edge-cache/sync":
            sync = edge_cache.sync_zone_cache_rules(self._data_dir())
            code = 200 if sync.get("ok") else (409 if sync.get("error") == "not_orchestrator" else 502)
            self._send(code, {"ok": bool(sync.get("ok")), "sync": sync})
            return
        m_remote_edge_sync = re.match(r"^/v1/remote-peers/([^/]+)/admin/edge-cache/sync$", path)
        if m_remote_edge_sync:
            data_dir_p = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            peer_id = m_remote_edge_sync.group(1)
            code, raw, ctype = remote_peers.proxy_json(
                data_dir_p,
                peer_id,
                "/v1/admin/edge-cache/sync",
                method="POST",
                body=b"{}",
                timeout_s=remote_peers._PROXY_SLOW_TIMEOUT_S,
            )
            self._send_proxy_body(code, raw, ctype)
            return
        m_remote_resume = re.match(r"^/v1/remote-peers/([^/]+)/lifecycle/resume$", path)
        if m_remote_resume:
            data_dir_p = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            peer_id = m_remote_resume.group(1)
            code, raw, ctype = remote_peers.proxy_json(
                data_dir_p,
                peer_id,
                "/v1/lifecycle/resume",
                method="POST",
                body=b"{}",
                timeout_s=30,
            )
            self._send_proxy_body(code, raw, ctype)
            return
        m_remote_gates = re.match(r"^/v1/remote-peers/([^/]+)/admin/ecosystem-gates$", path)
        if m_remote_gates:
            data_dir_p = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            peer_id = m_remote_gates.group(1)
            code, raw, ctype = remote_peers.proxy_json(
                data_dir_p,
                peer_id,
                "/v1/admin/ecosystem-gates",
                method="POST",
                body=json.dumps({"ticker": str(body.get("ticker") or body.get("anchor_ticker") or "")}).encode("utf-8"),
                timeout_s=30,
            )
            self._send_proxy_body(code, raw, ctype)
            return
        m_remote_upgrade = re.match(r"^/v1/remote-peers/([^/]+)/admin/upgrade$", path)
        if m_remote_upgrade:
            data_dir_p = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            peer_id = m_remote_upgrade.group(1)
            try:
                max_wait = int(body.get("max_wait_sec") or 90)
            except (TypeError, ValueError):
                max_wait = 90
            on_timeout = str(body.get("on_timeout") or "abort")
            if on_timeout not in ("abort", "force"):
                on_timeout = "abort"
            forwarded = {
                "mode": "upgrade",
                "require_apt_channel": True,
                "allow_git_fallback": False,
                "max_wait_sec": max(15, min(max_wait, 180)),
                "on_timeout": on_timeout,
            }
            requested_pkg = str(body.get("package") or "").strip()
            if requested_pkg:
                forwarded["package"] = requested_pkg
            if body.get("stash_dirty"):
                forwarded["stash_dirty"] = True
            code, raw, ctype = remote_peers.proxy_json(
                data_dir_p,
                peer_id,
                "/v1/admin/upgrade",
                method="POST",
                body=json.dumps(forwarded).encode("utf-8"),
                timeout_s=240,
            )
            self._send_proxy_body(code, raw, ctype)
            return
        m_remote_fms_cleanup = re.match(r"^/v1/remote-peers/([^/]+)/host/profile/fmsbench/cleanup$", path)
        if m_remote_fms_cleanup:
            data_dir_p = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            peer_id = m_remote_fms_cleanup.group(1)
            code, raw, ctype = remote_peers.proxy_json(
                data_dir_p,
                peer_id,
                "/v1/host/profile/fmsbench/cleanup",
                method="POST",
                body=b"{}",
                timeout_s=180,
            )
            self._send_proxy_body(code, raw, ctype)
            return
        m_remote_svc_start = re.match(r"^/v1/remote-peers/([^/]+)/container-services/([^/]+)/start$", path)
        if m_remote_svc_start:
            data_dir_p = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            peer_id = m_remote_svc_start.group(1)
            sid = m_remote_svc_start.group(2)
            code, raw, ctype = remote_peers.proxy_json(
                data_dir_p,
                peer_id,
                f"/v1/container-services/{sid}/start",
                method="POST",
                body=b"{}",
                timeout_s=remote_peers._PROXY_SLOW_TIMEOUT_S,
            )
            self._send_proxy_body(code, raw, ctype)
            return
        m_remote_cleanup = re.match(r"^/v1/remote-peers/([^/]+)/admin/cleanup$", path)
        if m_remote_cleanup:
            data_dir_p = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            peer_id = m_remote_cleanup.group(1)
            raw_body = json.dumps(body if isinstance(body, dict) else {}).encode("utf-8")
            code, raw, ctype = remote_peers.proxy_json(
                data_dir_p,
                peer_id,
                "/v1/admin/cleanup",
                method="POST",
                body=raw_body,
            )
            self._send_proxy_body(code, raw, ctype)
            return
        m_remote_svc_stop = re.match(r"^/v1/remote-peers/([^/]+)/container-services/([^/]+)/stop$", path)
        if m_remote_svc_stop:
            data_dir_p = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            peer_id = m_remote_svc_stop.group(1)
            sid = m_remote_svc_stop.group(2)
            code, raw, ctype = remote_peers.proxy_json(
                data_dir_p,
                peer_id,
                f"/v1/container-services/{sid}/stop",
                method="POST",
                body=b"{}",
                timeout_s=remote_peers._PROXY_SLOW_TIMEOUT_S,
            )
            self._send_proxy_body(code, raw, ctype)
            return
        m_remote_fms = re.match(r"^/v1/remote-peers/([^/]+)/host/profile/fmsbench$", path)
        if m_remote_fms:
            data_dir_p = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            peer_id = m_remote_fms.group(1)
            profile = str(body.get("profile") or "smoke")
            code, raw, ctype = remote_peers.proxy_json(
                data_dir_p,
                peer_id,
                "/v1/host/profile/fmsbench",
                method="POST",
                body=json.dumps({"profile": profile}).encode("utf-8"),
                timeout_s=60,
            )
            self._send_proxy_body(code, raw, ctype)
            return
        m_remote_bench = re.match(r"^/v1/remote-peers/([^/]+)/host/profile/benchmark$", path)
        if m_remote_bench:
            data_dir_p = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            peer_id = m_remote_bench.group(1)
            code, raw, ctype = remote_peers.proxy_json(
                data_dir_p,
                peer_id,
                "/v1/host/profile/benchmark",
                method="POST",
                body=b"{}",
                timeout_s=200,
            )
            self._send_proxy_body(code, raw, ctype)
            return
        if path == "/v1/host/profile/benchmark":
            from fleet_server import host_profile

            data_dir_p = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            out, _err = host_profile.run_benchmark(data_dir_p)
            code = 200 if out.get("ok") else 429 if out.get("error") == "cooldown" else 503
            self._send(code, out)
            return
        if path == "/v1/host/profile/fmsbench":
            from fleet_server import fmsbench_runs

            data_dir_p = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            profile = str(body.get("profile") or "smoke")
            out, code = fmsbench_runs.start_run(data_dir_p, profile)
            self._send(code, out)
            return
        if path == "/v1/mesh/benchmarks/run":
            from fleet_server import fmsbench_runs

            data_dir_p = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            suite = str(body.get("suite") or "")
            profile = str(body.get("profile") or "standard")
            out, code = fmsbench_runs.start_batch(data_dir_p, suite, profile=profile)
            self._send(code, out)
            return
        if path == "/v1/host/profile/fmsbench/cleanup":
            from fleet_server import fmsbench_runs

            data_dir_p = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            out, code = fmsbench_runs.cleanup_saved_run(data_dir_p)
            self._send(code, out)
            return
        if path == "/v1/mesh/offload/advise":
            from fleet_server import mesh_advise

            data_dir_p = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            workload = str(body.get("workload") or "")
            if workload == "agentic_dev":
                out = mesh_advise.advise_agentic_dev(data_dir_p, Path(self.server.db_path))
                self._send(200, out)
                return
            if workload == "cursor_ecosystem":
                out = mesh_advise.advise_cursor_ecosystem(data_dir_p)
                self._send(200, out)
                return
            try:
                cpu_s = float(body.get("cpu_seconds") or 0)
                xfer = float(body.get("transfer_mb") or 0)
            except (TypeError, ValueError):
                self._send(400, {"ok": False, "error": "invalid_input"})
                return
            sid = str(body.get("service_id") or "")
            out = mesh_advise.advise(data_dir_p, Path(self.server.db_path), service_id=sid, cpu_seconds=cpu_s, transfer_mb=xfer)
            self._send(200 if out.get("ok") else 400, out)
            return
        if path == "/v1/admin/security/blocks":
            from fleet_server import request_guard, security_store

            action = str(body.get("action") or "list")
            conn = store.connect(self.server.db_path)
            try:
                if action == "unblock":
                    src = str(body.get("source") or "").strip()
                    if not src:
                        self._send(400, {"ok": False, "error": "source_required"})
                        return
                    security_store.remove_block(conn, src)
                    self._send(200, {"ok": True, "unblocked": src})
                    return
            finally:
                conn.close()
            self._send(200, request_guard.blocks_payload(self.server.db_path))
            return
        if path == "/v1/admin/security/agent/test":
            from fleet_server import security_agent

            self._send(200, security_agent.send_test_alert())
            return
        if self._handle_environments("POST", body=body):
            return
        if self._handle_flows("POST", body=body):
            return
        if path == "/v1/cooldown-events":
            raw_d = body.get("duration_s")
            try:
                dur = float(raw_d) if raw_d is not None else -1.0
            except (TypeError, ValueError):
                dur = -1.0
            if dur < 0 or dur != dur:
                self._send(400, {"ok": False, "error": "invalid_body", "detail": "duration_s must be a non-negative number"})
                return
            max_s_raw = str(os.environ.get("FLEET_COOLDOWN_EVENT_MAX_S") or "").strip()
            try:
                max_s = float(max_s_raw) if max_s_raw else 86400.0
            except ValueError:
                max_s = 86400.0
            if max_s <= 0:
                max_s = 86400.0
            accepted = min(dur, max_s)
            clamped = accepted < dur
            kind = str(body.get("kind") or "thermal_llm_guard").strip() or "thermal_llm_guard"
            meta = body.get("meta") if isinstance(body.get("meta"), dict) else None
            conn = store.connect(self.server.db_path)
            try:
                row_id = store.insert_cooldown_event(
                    conn,
                    duration_s=accepted,
                    kind=kind,
                    meta=meta,
                )
            except ValueError as ex:
                self._send(400, {"ok": False, "error": "invalid_body", "detail": str(ex)[:800]})
                return
            finally:
                conn.close()
            self._send(
                201,
                {
                    "ok": True,
                    "id": row_id,
                    "accepted_duration_s": round(accepted, 6),
                    "clamped": clamped,
                },
            )
            return
        if path == "/v1/migrations":
            source_label = str(body.get("source_label") or "")
            target_label = str(body.get("target_label") or "")
            meta = body.get("meta") if isinstance(body.get("meta"), dict) else {}
            include_restore = bool(body.get("include_restore_step"))
            conn = store.connect(self.server.db_path)
            try:
                out = fleet_migrations.create_migration_session(
                    conn,
                    source_label=source_label,
                    target_label=target_label,
                    meta=meta,
                    include_restore_step=include_restore,
                )
            finally:
                conn.close()
            self._send(201, {"ok": True, **out})
            return
        if path == "/v1/jobs":
            if lifecycle.is_draining():
                self._send(503, {"ok": False, "error": "fleet_draining", "detail": "Upgrade in progress"})
                return
            kind = str(body.get("kind") or "").strip()
            argv = body.get("argv")
            if kind != "docker_argv" or not isinstance(argv, list):
                self._send(400, {"ok": False, "error": "invalid_body"})
                return
            session_id = str(body.get("session_id") or "")
            meta = body.get("meta") if isinstance(body.get("meta"), dict) else {}
            meta = dict(meta)
            if str(meta.get("container_class") or "").strip().lower() == "empty":
                self._send(
                    400,
                    {
                        "ok": False,
                        "error": "empty_container_class_not_supported",
                        "detail": "container_class empty is internal-only and cannot be queued via /v1/jobs.",
                    },
                )
                return
            if meta.get("use_fleet_template_image"):
                reqs_raw = meta.get("requirements")
                if not isinstance(reqs_raw, list) or not reqs_raw:
                    self._send(
                        400,
                        {
                            "ok": False,
                            "error": "invalid_body",
                            "detail": "meta.requirements must be a non-empty list when meta.use_fleet_template_image is set.",
                        },
                    )
                    return
                data_dir_tpl = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
                container_layout.ensure_layout(data_dir_tpl)
                req_ids = [str(x) for x in reqs_raw]
                build_if_missing = container_templates.meta_build_template_if_missing(meta)
                res = container_templates.resolve_api_payload(
                    data_dir_tpl, req_ids, build_if_missing=build_if_missing
                )
                if not res.get("ok") or not res.get("image"):
                    self._send(
                        400,
                        {
                            "ok": False,
                            "error": "template_resolve_failed",
                            "detail": res,
                        },
                    )
                    return
                argv = container_templates.inject_template_image_into_docker_argv(
                    list(argv), str(res["image"])
                )
            if meta.get("workspace_upload_required"):
                meta["workspace_state"] = "pending_upload"
            conn = store.connect(self.server.db_path)
            try:
                jid = store.insert_job(conn, kind=kind, argv=argv, session_id=session_id, meta=meta)
            finally:
                conn.close()
            if not meta.get("workspace_upload_required"):
                runner.spawn(self.server.db_path, jid)
            self._send(201, {"ok": True, "id": jid, "status": "queued"})
            return
        if path == "/v1/containers/dispose":
            cid = str(body.get("container_id") or "").strip()
            ok, detail = runner.dispose_container(cid)
            self._send(200 if ok else 400, {"ok": ok, "container_id": cid, "detail": detail})
            return
        if path == "/v1/admin/test-fleet":
            try:
                n = int(body.get("count", 5))
            except (TypeError, ValueError):
                n = 5
            try:
                out = spawn_test_fleet(self.server.db_path, count=n)
                self._send(200, out)
            except FileNotFoundError as ex:
                self._send(500, {"ok": False, "error": "probe_script_missing", "detail": str(ex)})
            except Exception as ex:  # noqa: BLE001
                self._send(500, {"ok": False, "error": "test_fleet_failed", "detail": str(ex)[:800]})
            return
        if path == "/v1/lifecycle/prepare-stop":
            out = lifecycle.prepare_stop(body)
            self._send(200, out)
            return
        if path == "/v1/lifecycle/resume":
            lifecycle.resume()
            self._send(200, {"ok": True, "resumed": True})
            return
        if path == "/v1/admin/cursor-cli":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            result = cursor_cli_job.submit(Path(self.server.db_path), body if isinstance(body, dict) else {})
            http = int(result.pop("http"))
            self._send(http, result)
            return
        if path == "/v1/admin/ecosystem-gates":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            from fleet_server import ecosystem_gates

            result = ecosystem_gates.enqueue(body if isinstance(body, dict) else {})
            http = int(result.pop("http", 200))
            self._send(http, result)
            return
        if path == "/v1/admin/ecosystem-store/pull":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            from fleet_server.ecosystem_store_pull import pull

            result = pull(self._data_dir(), body if isinstance(body, dict) else {})
            http = int(result.pop("http", 200))
            self._send(http, result)
            return
        if path == "/v1/admin/ecosystem-store/cluster":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            from fleet_server.ecosystem_store_pull import build_cluster

            result = build_cluster(self._data_dir(), body if isinstance(body, dict) else {})
            http = int(result.pop("http", 200))
            self._send(http, result)
            return
        if path == "/v1/admin/temp-jobs":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            from fleet_server import temp_jobs

            result = temp_jobs.submit(Path(self.server.db_path), body if isinstance(body, dict) else {})
            http = int(result.pop("http"))
            self._send(http, result)
            return
        if path == "/v1/admin/forge-agents-roadrunner-rollout":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            from fleet_server import forge_agents_rollout

            sync = str(body.get("sync") or "").strip().lower() in ("1", "true", "yes")
            result = forge_agents_rollout.schedule(self._data_dir(), body if isinstance(body, dict) else {}, sync=sync)
            http = int(result.pop("http"))
            self._send(http, result)
            return
        if path == "/v1/admin/agentic-dev/branch-gc":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            from fleet_server import branch_gc_job

            result = branch_gc_job.run(body)
            http = int(result.pop("http"))
            self._send(http, result)
            return
        if path in ("/v1/admin/agentic-dev-task", "/v1/admin/code-review-task"):
            if not self._auth_ok():
                self._send_unauthorized()
                return
            kind = agentic_dev_job.JOB_KIND if path.endswith("agentic-dev-task") else agentic_dev_job.REVIEW_KIND
            result = agentic_dev_job.submit(
                Path(self.server.db_path), self._data_dir(), body if isinstance(body, dict) else {}, kind=kind
            )
            http = int(result.pop("http"))
            self._send(http, result)
            return
        m_cred = re.match(r"^/v1/admin/agentic-dev-task/([^/]+)/credential$", path)
        if m_cred:
            if not self._auth_ok():
                self._send_unauthorized()
                return
            result = agentic_dev_job.attach_credential(
                Path(self.server.db_path), self._data_dir(), m_cred.group(1), body if isinstance(body, dict) else {}
            )
            http = int(result.pop("http"))
            self._send(http, result)
            return
        if path == "/v1/admin/upgrade":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            data_dir_u = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            out = upgrade_service.run_upgrade(
                self._repo_root(),
                data_dir_u,
                Path(self.server.db_path),
                body,
                schedule_restart_fn=self_update.schedule_post_git_and_restart,
            )
            code = 200
            if not out.get("ok"):
                code = 409 if out.get("error") == "upgrade_blocked" else 400
            elif out.get("status") == "queued":
                code = 202
            self._send(code, out)
            return
        if path == "/v1/admin/guardian" or path.startswith("/v1/admin/guardian/"):
            if not self._auth_ok():
                self._send_unauthorized()
                return
            from fleet_server import guardian_proxy

            raw_body = json.dumps(body or {}).encode("utf-8")
            code, raw, ctype = guardian_proxy.forward("POST", path, raw_body)
            self._send_proxy_body(code, raw, ctype)
            return
        m_remote_guard = re.match(
            r"^/v1/remote-peers/([^/]+)/admin/guardian/findings/([^/]+)/decision$",
            path,
        )
        if m_remote_guard:
            data_dir_p = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            peer_id, finding_id = m_remote_guard.group(1), m_remote_guard.group(2)
            code, raw, ctype = remote_peers.proxy_json(
                data_dir_p,
                peer_id,
                f"/v1/admin/guardian/findings/{finding_id}/decision",
                method="POST",
                body=json.dumps(body or {}).encode("utf-8"),
                timeout_s=20,
            )
            self._send_proxy_body(code, raw, ctype)
            return
        if path == "/v1/admin/package-upgrade":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            raw = dict(body or {})
            raw.setdefault("mode", "upgrade")
            raw["channel"] = install_channel.detect_install_channel(
                Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            )
            if raw["channel"] not in ("apt_user", "apt_system"):
                self._send(
                    400,
                    {
                        "ok": False,
                        "error": "not_apt_channel",
                        "install_channel": raw["channel"],
                    },
                )
                return
            data_dir_u = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            out = upgrade_service.run_upgrade(
                self._repo_root(),
                data_dir_u,
                Path(self.server.db_path),
                raw,
                schedule_restart_fn=self_update.schedule_post_git_and_restart,
            )
            code = 202 if out.get("status") == "queued" else (409 if out.get("error") == "upgrade_blocked" else 400)
            if out.get("ok") and out.get("status") != "queued":
                code = 200
            self._send(code, out)
            return
        if path == "/v1/admin/git-self-update":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            data_dir_u = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            out = upgrade_service.git_self_update_deprecated_response(data_dir_u)
            self._send(400, out)
            return
        if path == "/v1/admin/migration-scratch-gc":
            dry_run = str(body.get("dry_run") or "").strip().lower() in {"1", "true", "yes", "on"}
            out = fleet_migrations.gc_stale_migration_scratch(
                self._data_dir(),
                self.server.db_path,
                dry_run=dry_run,
            )
            self._send(200, out)
            return
        if path == "/v1/admin/space/run":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            tier = int(body.get("tier") or 0)
            dry_run = str(body.get("dry_run", True)).strip().lower() in {"1", "true", "yes", "on"}
            out = space_guardian.run_tier(
                self._data_dir(),
                self.server.db_path,
                tier,
                dry_run=dry_run,
                trigger="manual",
            )
            code = 200 if out.get("ok", True) else 409
            self._send(code, out)
            return
        if path == "/v1/admin/memory/run":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            tier = int(body.get("tier") or 0)
            dry_run = str(body.get("dry_run", True)).strip().lower() in {"1", "true", "yes", "on"}
            sid = str(body.get("service_id") or "").strip() or None
            out = memory_guardian.run_tier(
                self._data_dir(),
                self.server.db_path,
                tier,
                dry_run=dry_run,
                trigger="manual",
                service_id=sid,
            )
            code = 200 if out.get("ok", True) else 409
            self._send(code, out)
            return
        if path == "/v1/admin/memory/ensure-running":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            target = str(body.get("target_id") or body.get("id") or "host-ollama").strip()
            try:
                wait_sec = float(body.get("wait_sec") or 90.0)
            except (TypeError, ValueError):
                wait_sec = 90.0
            out = memory_guardian.ensure_running(self._data_dir(), target, wait_sec=wait_sec)
            code = 200 if out.get("ok") else 409
            self._send(code, out)
            return
        if path == "/v1/admin/space/approve":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            name = str(body.get("volume_name") or body.get("name") or "").strip()
            out = space_guardian.approve_volume(self._data_dir(), name)
            code = 200 if out.get("ok") else 400
            self._send(code, out)
            return
        if path == "/v1/admin/cleanup":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            out = fleet_cleanup.run_cleanup(self._data_dir(), self.server.db_path, body)
            if out.get("error") in {
                "targets_must_be_object",
                "rollout_backups_must_be_object",
            } or str(out.get("error") or "").startswith("cleanup_target_not_allowed"):
                self._send(400, out)
                return
            code = 200 if out.get("ok", True) else 409
            self._send(code, out)
            return
        if path == "/v1/admin/sync-container-types":
            added = container_layout.sync_builtin_types(self._data_dir())
            self._send(200, {"ok": True, "added": added})
            return
        m_svc_rollout = re.match(r"^/v1/managed-services/([^/]+)/rollout$", path)
        if m_svc_rollout:
            if not self._auth_ok():
                self._send_unauthorized()
                return
            service_id = m_svc_rollout.group(1)
            try:
                out = service_rollout.schedule_rollout(service_id, body)
            except FileNotFoundError as ex:
                self._send(400, {"ok": False, "error": "rollout_script_missing", "detail": str(ex)[:400]})
                return
            if out.get("error") == "rollout_in_progress":
                code = 409
            elif out.get("error") == "unknown_rollout_keys":
                code = 400
            elif out.get("ok"):
                code = 200
            else:
                code = 502
            self._send(code, out)
            return
        if path == "/v1/admin/forge-llm-control-plane-rollout":
            sync = str(body.get("sync") or "").strip().lower() in ("1", "true", "yes")
            runner_apply = str(body.get("runner_apply") or "").strip().lower() or None
            try:
                if sync:
                    out = forge_llm_rollout.run_rollout_sync(self._repo_root(), runner_apply=runner_apply)
                else:
                    out = forge_llm_rollout.schedule_rollout(self._repo_root(), runner_apply=runner_apply)
            except FileNotFoundError as ex:
                self._send(400, {"ok": False, "error": "rollout_script_missing", "detail": str(ex)[:400]})
                return
            except ValueError:
                self._send(
                    400,
                    {"ok": False, "error": "invalid_runner_apply", "detail": "runner_apply must be observe|apply"},
                )
                return
            code = 200 if out.get("ok") else 502
            self._send(code, out)
            return
        if path == "/v1/admin/lcdl-nn-gpu-worker-build":
            from fleet_server import lcdl_gpu_worker_build

            overrides = {
                key: body.get(key)
                for key in ("forge_lcdl_root", "forge_lcdl_git_ref", "forge_lcdl_nn_gpu_image")
                if body.get(key)
            }
            try:
                out = lcdl_gpu_worker_build.schedule_build(self._repo_root(), overrides=overrides or None)
            except FileNotFoundError as ex:
                self._send(400, {"ok": False, "error": "build_script_missing", "detail": str(ex)[:400]})
                return
            self._send(200, out)
            return
        if path == "/v1/admin/forge-market-env":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            from fleet_server import forge_market_env

            code, out = forge_market_env.update(body if isinstance(body, dict) else {})
            self._send(code, out)
            return
        if path == "/v1/admin/forge-market-dev-pg-relay":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            from fleet_server import pg_relay

            data_dir_p = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            code, out = pg_relay.handle_admin(data_dir_p, "POST", body if isinstance(body, dict) else {})
            self._send(code, out)
            return
        if path in ("/v1/admin/forge-market-dev-subset", "/v1/admin/forge-market-dev-subset/status"):
            if not self._auth_ok():
                self._send_unauthorized()
                return
            import subprocess, threading, time as _time

            _status_dir = Path.home() / ".local" / "state" / "forge-fleet"
            _status_dir.mkdir(parents=True, exist_ok=True)
            _status_file = _status_dir / "dev-subset-status.json"

            if path == "/v1/admin/forge-market-dev-subset/status":
                if not _status_file.exists():
                    self._send(404, {"ok": False, "error": "no_subset_job"})
                else:
                    try:
                        self._send(200, json.loads(_status_file.read_text()))
                    except Exception:
                        self._send(500, {"ok": False, "error": "status_read_error"})
                return

            # POST — start or re-start the subset copy in a background thread.
            _force = bool((body or {}).get("force"))
            if _status_file.exists() and not _force:
                try:
                    _prev = json.loads(_status_file.read_text())
                    if _prev.get("running"):
                        # Treat as stale if started more than 20 min ago (daemon restart
                        # kills the background thread but leaves running:true in the file).
                        import datetime as _dt
                        _started = _prev.get("started_at", "")
                        _stale = False
                        if _started:
                            try:
                                _age = (_dt.datetime.now(_dt.timezone.utc) -
                                        _dt.datetime.fromisoformat(_started.replace("Z", "+00:00"))).total_seconds()
                                _stale = _age > 1200  # 20 min
                            except Exception:
                                _stale = False
                        if not _stale:
                            self._send(409, {"ok": False, "error": "subset_already_running",
                                            "started_at": _started})
                            return
                except Exception:
                    pass

            market_root = Path(
                str((body or {}).get("forge_market_root") or os.environ.get("FORGE_MARKET_ROOT") or "")
            )
            candidates = [
                market_root,
                Path("/home/administrator/forge-market"),
                Path.home() / "forge-market",
            ]
            root = next((p for p in candidates if p and (p / "src" / "forge_market").is_dir()), None)
            if root is None:
                self._send(400, {"ok": False, "error": "forge_market_root_missing"})
                return
            prod_url = str(
                (body or {}).get("prod_url")
                or "postgresql://forge_market:forge_market_dev@127.0.0.1:15432/forge_market"
            )
            dev_url = str(
                (body or {}).get("dev_url")
                or "postgresql://forge_market:forge_market_dev@127.0.0.1:15433/forge_market"
            )

            _has_docker = (
                subprocess.run(
                    ["docker", "info"],
                    capture_output=True, text=True, timeout=10, check=False,
                ).returncode == 0
            )

            def _run_subset() -> None:
                _status_file.write_text(json.dumps(
                    {"ok": None, "running": True, "started_at": _time.strftime("%Y-%m-%dT%H:%M:%SZ", _time.gmtime())}
                ))
                try:
                    # All env-gated migration confirm flags — ensures DEV reaches full
                    # schema parity with PROD regardless of the mounted source version.
                    _confirm_flags: list[str] = []
                    for _cf in (
                        "FORGE_MARKET_CONFIRM_BARS_V2_DROP",
                        "FORGE_MARKET_CONFIRM_COVERAGE_V2_DROP",
                        "FORGE_MARKET_CONFIRM_OBS_DICTIONARY",
                        "FORGE_MARKET_CONFIRM_ATTR_V3_DROP",
                        "FORGE_MARKET_CONFIRM_DICTIONARY_DROPS",
                        "FORGE_MARKET_CONFIRM_LEGACY_ROLLUP_DROP",
                        "FORGE_MARKET_CONFIRM_NARRATIVE_LLM_STATUS_DICT",
                        "FORGE_MARKET_CONFIRM_FILINGS_FORM_DICT",
                        "FORGE_MARKET_CONFIRM_NARRATIVE_OBS_DICT",
                        "FORGE_MARKET_CONFIRM_STOCK_PRICES_TICKER_ID",
                        "FORGE_MARKET_CONFIRM_KPI_OBS_DICT",
                        "FORGE_MARKET_CONFIRM_INGEST_ARTIFACT_STATUS_DICT",
                        "FORGE_MARKET_CONFIRM_EXPAND_TEXT_DROPS",
                        "FORGE_MARKET_CONFIRM_STOCK_PRICES_TICKER_DROP",
                        "FORGE_MARKET_CONFIRM_KPI_OBS_TEXT_DROP",
                        "FORGE_MARKET_CONFIRM_RULE_PACK_DROP",
                        "FORGE_MARKET_CONFIRM_STOCK_PRICES_DROP",
                        "FORGE_MARKET_CONFIRM_DUPLICATE_TABLE_DROP",
                        "FORGE_MARKET_CONFIRM_ISSUER_FACTS_DROP",
                        "FORGE_MARKET_CONFIRM_ARCHIVE_DROP",
                    ):
                        _confirm_flags += ["-e", f"{_cf}=1"]
                    if _has_docker:
                        proc = subprocess.run(
                            [
                                "docker", "run", "--rm",
                                "--network", "host",
                                # Mount the full repo root so paths.REPO_ROOT
                                # (parents[2] of paths.py) resolves to /fm_root.
                                "-v", f"{root}:/fm_root:ro",
                                "-e", f"FORGE_MARKET_PROD_DATABASE_URL={prod_url}",
                                "-e", f"FORGE_MARKET_DEV_DATABASE_URL={dev_url}",
                                "-e", "PYTHONPATH=/fm_root/src",
                            ] + _confirm_flags + [
                                "python:3.12-slim",
                                "bash", "-c",
                                (
                                    "pip install -q 'psycopg[binary]' pyyaml && "
                                    "python3 -c \""
                                    "import sys, os; sys.path.insert(0, '/fm_root/src'); "
                                    "import forge_market.operator.dev_subset as d; "
                                    "d.SKIP_TABLES = d.SKIP_TABLES | frozenset({"
                                    "'studio_load_metrics_1m','studio_load_metrics_1h','studio_load_metrics_1d'"
                                    "}); "
                                    "sys.exit(d.main())"
                                    "\""
                                ),
                            ],
                            capture_output=True, text=True, timeout=3600, check=False,
                        )
                    else:
                        env = os.environ.copy()
                        env["PYTHONPATH"] = str(root / "src")
                        env["FORGE_MARKET_PROD_DATABASE_URL"] = prod_url
                        env["FORGE_MARKET_DEV_DATABASE_URL"] = dev_url
                        for _cf in (
                            "FORGE_MARKET_CONFIRM_BARS_V2_DROP",
                            "FORGE_MARKET_CONFIRM_COVERAGE_V2_DROP",
                            "FORGE_MARKET_CONFIRM_OBS_DICTIONARY",
                            "FORGE_MARKET_CONFIRM_ATTR_V3_DROP",
                            "FORGE_MARKET_CONFIRM_DICTIONARY_DROPS",
                            "FORGE_MARKET_CONFIRM_LEGACY_ROLLUP_DROP",
                            "FORGE_MARKET_CONFIRM_NARRATIVE_LLM_STATUS_DICT",
                            "FORGE_MARKET_CONFIRM_FILINGS_FORM_DICT",
                            "FORGE_MARKET_CONFIRM_NARRATIVE_OBS_DICT",
                            "FORGE_MARKET_CONFIRM_STOCK_PRICES_TICKER_ID",
                            "FORGE_MARKET_CONFIRM_KPI_OBS_DICT",
                            "FORGE_MARKET_CONFIRM_INGEST_ARTIFACT_STATUS_DICT",
                            "FORGE_MARKET_CONFIRM_EXPAND_TEXT_DROPS",
                            "FORGE_MARKET_CONFIRM_STOCK_PRICES_TICKER_DROP",
                            "FORGE_MARKET_CONFIRM_KPI_OBS_TEXT_DROP",
                            "FORGE_MARKET_CONFIRM_RULE_PACK_DROP",
                            "FORGE_MARKET_CONFIRM_STOCK_PRICES_DROP",
                            "FORGE_MARKET_CONFIRM_DUPLICATE_TABLE_DROP",
                            "FORGE_MARKET_CONFIRM_ISSUER_FACTS_DROP",
                            "FORGE_MARKET_CONFIRM_ARCHIVE_DROP",
                        ):
                            env[_cf] = "1"
                        proc = subprocess.run(
                            ["python3", "-m", "forge_market.operator.dev_subset"],
                            cwd=str(root), env=env,
                            capture_output=True, text=True, timeout=3600, check=False,
                        )
                    try:
                        payload: dict[str, Any] = json.loads(proc.stdout.strip().splitlines()[-1]) if proc.stdout.strip() else {}
                    except json.JSONDecodeError:
                        payload = {"ok": False, "error": "subset_output_invalid", "stdout": proc.stdout[-400:]}
                    if proc.returncode != 0:
                        payload.setdefault("ok", False)
                        payload["stderr"] = (proc.stderr or "")[-400:]
                except Exception as exc:
                    payload = {"ok": False, "error": "subset_exception", "detail": str(exc)[:400]}
                payload["running"] = False
                payload["finished_at"] = _time.strftime("%Y-%m-%dT%H:%M:%SZ", _time.gmtime())
                _status_file.write_text(json.dumps(payload))

            threading.Thread(target=_run_subset, daemon=True).start()
            self._send(200, {
                "ok": True, "scheduled": True,
                "note": "Poll GET /v1/admin/forge-market-dev-subset/status for result.",
            })
            return
        if path == "/v1/admin/forge-market-dev-retire-app":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            import subprocess

            mercury = str((body or {}).get("mercury_health_url") or "").strip()
            if mercury:
                import urllib.request

                try:
                    with urllib.request.urlopen(mercury, timeout=8) as resp:
                        raw = resp.read().decode("utf-8", errors="replace")
                    health = json.loads(raw) if raw else {}
                except (OSError, json.JSONDecodeError, ValueError) as exc:
                    self._send(503, {"ok": False, "error": "mercury_dev_unhealthy", "detail": str(exc)[:200]})
                    return
                if str(health.get("service") or "") != "forge-market-studio":
                    self._send(503, {"ok": False, "error": "mercury_dev_unhealthy", "health": health})
                    return
            proc = subprocess.run(
                ["docker", "stop", "forge-market-app-dev"],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            if proc.returncode != 0:
                self._send(
                    500,
                    {
                        "ok": False,
                        "error": "stop_failed",
                        "detail": (proc.stderr or proc.stdout or "")[-300:],
                    },
                )
                return
            self._send(
                200,
                {
                    "ok": True,
                    "stopped": "forge-market-app-dev",
                    "kept": "forge-market-postgres-dev",
                },
            )
            return
        if path == "/v1/admin/forge-market-studio-rollout":
            sync = str(body.get("sync") or "").strip().lower() in ("1", "true", "yes")
            overrides = {
                k: body.get(k)
                for k in (
                    "forge_market_root",
                    "forge_market_studio_root",
                    "forge_market_compose_files",
                    "forge_market_studio_host_port",
                    "forge_market_dockerfile",
                    "forge_market_git_ref",
                    "forge_market_git_fallback_root",
                    "forge_market_docker_build_no_cache",
                    "forge_market_sec_contact",
                    "forge_market_run_schema_migrate",
                    "run_schema_migrate",
                    "forge_market_skip_build",
                    "forge_market_skip_ui_build",
                    "forge_market_kitchensink_root",
                    "forge_market_app_image",
                    "forge_market_env",
                    "forge_market_git_sha",
                    "forge_market_purge_symbols",
                    "forge_market_confirm_coverage_v2_drop",
                    "forge_market_confirm_bars_v2_drop",
                    "forge_market_confirm_obs_dictionary",
                    "forge_market_job_drain_mode",
                    "forge_market_pause_scheduler",
                    "forge_market_job_pause_timeout_sec",
                    "forge_market_job_drain_timeout_sec",
                    "forge_market_skip_git_sync",
                    "forge_market_git_hard_reset",
                    "skip_backup",
                    "forge_market_skip_backup",
                    "confirm_attr_v3_drop",
                    "forge_market_confirm_attr_v3_drop",
                    "confirm_dictionary_drops",
                    "forge_market_confirm_dictionary_drops",
                    "forge_market_confirm_narrative_llm_status_dict",
                    "forge_market_confirm_filings_form_dict",
                    "forge_market_confirm_narrative_obs_dict",
                    "forge_market_confirm_stock_prices_ticker_id",
                    "forge_market_confirm_kpi_obs_dict",
                    "forge_market_confirm_ingest_artifact_status_dict",
                    "forge_market_confirm_expand_text_drops",
                    "forge_market_confirm_stock_prices_ticker_drop",
                    "forge_market_confirm_kpi_obs_text_drop",
                    "forge_market_confirm_legacy_rollup_drop",
                    "forge_market_confirm_duplicate_table_drop",
                    "forge_market_confirm_issuer_facts_drop",
                    "forge_market_confirm_archive_drop",
                    "forge_market_confirm_stock_prices_drop",
                    "forge_market_confirm_rule_pack_drop",
                    "confirm_legacy_rollup_drop",
                    "forge_market_drop_legacy_rollups",
                    "forge_market_period_completion_v3",
                    "verify_suites",
                    "forge_market_backend_version",
                    "forge_market_harvest_catch_up",
                    "forge_market_async_rollup",
                    "forge_market_harvest_derive_on_upload",
                    "forge_market_studio_priority_workers",
                )
                if body.get(k) is not None
            }
            try:
                if sync:
                    out = forge_market_studio_rollout.run_rollout_sync(self._repo_root(), overrides=overrides or None)
                else:
                    out = forge_market_studio_rollout.schedule_rollout(self._repo_root(), overrides=overrides or None)
            except FileNotFoundError as ex:
                self._send(400, {"ok": False, "error": "rollout_script_missing", "detail": str(ex)[:400]})
                return
            if out.get("error") == "rollout_in_progress":
                code = 409
            elif out.get("ok"):
                code = 200
            else:
                code = 502
            self._send(code, out)
            return
        if path == "/v1/admin/forge-market-rollout-slot/release":
            from fleet_server import rollout_slot

            service_id = str(body.get("service_id") or "market-studio").strip()
            rollout_slot.release(service_id, "")
            self._send(200, {"ok": True, "service_id": service_id, "released": True})
            return
        if path == "/v1/admin/forge-market-pattern-rollups-backfill":
            sync = str(body.get("sync") or "").strip().lower() in ("1", "true", "yes")
            overrides = {
                k: body.get(k)
                for k in (
                    "forge_market_env",
                    "forge_market_root",
                    "forge_market_compose_files",
                    "tickers",
                    "intervals",
                    "limit",
                    "checkpoint",
                    "dry_run",
                )
                if body.get(k) is not None
            }
            try:
                if sync:
                    out = forge_market_pattern_rollups_backfill.run_backfill_sync(
                        self._repo_root(),
                        overrides=overrides or None,
                    )
                else:
                    out = forge_market_pattern_rollups_backfill.schedule_backfill(
                        self._repo_root(),
                        overrides=overrides or None,
                    )
            except FileNotFoundError as ex:
                self._send(400, {"ok": False, "error": "backfill_script_missing", "detail": str(ex)[:400]})
                return
            if out.get("error") == "rollout_in_progress":
                code = 409
            elif out.get("ok"):
                code = 200
            else:
                code = 502
            self._send(code, out)
            return
        data_dir_p = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
        if path == "/v1/fleet-apps/install":
            app_id = str(body.get("app_id") or "").strip()
            version = str(body.get("version") or "").strip() or None
            catalog_url = str(body.get("catalog_url") or "").strip() or None
            try:
                rec = fleet_apps.install_from_catalog(
                    data_dir_p, app_id, version=version, catalog_url=catalog_url
                )
            except ValueError as ex:
                self._send(400, {"ok": False, "error": str(ex)[:800]})
                return
            self._send(200, {"ok": True, **rec})
            return
        if path == "/v1/fleet-apps/upgrade":
            app_id = str(body.get("app_id") or "").strip()
            catalog_url = str(body.get("catalog_url") or "").strip() or None
            try:
                rec = fleet_apps.upgrade_from_catalog(data_dir_p, app_id, catalog_url=catalog_url)
            except ValueError as ex:
                self._send(400, {"ok": False, "error": str(ex)[:800]})
                return
            self._send(200, {"ok": True, **rec})
            return
        mfa_act = re.match(r"^/v1/fleet-apps/([^/]+)/actions/([^/]+)$", path)
        if mfa_act:
            app_id = mfa_act.group(1)
            action = mfa_act.group(2)
            try:
                payload = fleet_apps.call_action_handler(data_dir_p, app_id, action, body)
            except PermissionError as ex:
                self._send(403, {"ok": False, "error": str(ex)[:800]})
                return
            except ValueError as ex:
                code = 404 if "not_installed" in str(ex) or "unknown" in str(ex) else 400
                self._send(code, {"ok": False, "error": str(ex)[:800]})
                return
            if isinstance(payload, dict):
                out = dict(payload)
                out.setdefault("ok", True)
                self._send(200, out)
            else:
                self._send(200, {"ok": True, "result": payload})
            return
        container_layout.ensure_layout(data_dir_p)

        def _forge_llm_record_or_503() -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
            sid = container_layout.pick_primary_forge_llm_service_id(data_dir_p)
            if sid is None:
                return None, {
                    "ok": False,
                    "error": "forge_llm_not_configured",
                    "detail": "Add a forge_llm service (POST /v1/container-services) or set FLEET_FORGE_LLM_ROOT for auto-migration.",
                }
            rec = container_layout.read_service(data_dir_p, sid)
            if rec is None or str(rec.get("type_id")) != "forge_llm":
                return None, {"ok": False, "error": "forge_llm_service_invalid"}
            return rec, None

        m_start = re.match(r"^/v1/container-services/([^/]+)/start$", path)
        if m_start:
            sid = m_start.group(1)
            rec = container_layout.read_service(data_dir_p, sid)
            if rec is None:
                self._send(404, {"ok": False, "error": "not_found"})
                return
            rec_ok, err = _managed_compose_record(rec, data_dir_p)
            if rec_ok is None:
                self._send(400, err or {"ok": False, "error": "unsupported_service_type"})
                return
            try:
                out = managed_compose_service.start_for_record(rec_ok)
            except (ValueError, FileNotFoundError) as ex:
                self._send(400, {"ok": False, "error": "invalid_service_record", "detail": str(ex)[:800]})
                return
            code = 200 if out.get("ok") else 502
            merged = dict(out)
            merged["ok"] = bool(out.get("ok"))
            self._send(code, merged)
            return
        m_stop = re.match(r"^/v1/container-services/([^/]+)/stop$", path)
        if m_stop:
            sid = m_stop.group(1)
            rec = container_layout.read_service(data_dir_p, sid)
            if rec is None:
                self._send(404, {"ok": False, "error": "not_found"})
                return
            rec_ok, err = _managed_compose_record(rec, data_dir_p)
            if rec_ok is None:
                self._send(400, err or {"ok": False, "error": "unsupported_service_type"})
                return
            try:
                out = managed_compose_service.stop_for_record(rec_ok)
            except (ValueError, FileNotFoundError) as ex:
                self._send(400, {"ok": False, "error": "invalid_service_record", "detail": str(ex)[:800]})
                return
            code = 200 if out.get("ok") else 502
            merged = dict(out)
            merged["ok"] = bool(out.get("ok"))
            self._send(code, merged)
            return
        if path == "/v1/container-services":
            try:
                raw_sid = str(body.get("id") or "").strip().lower()
                if raw_sid:
                    service_id = raw_sid
                else:
                    service_id = container_layout.allocate_forge_llm_service_id(data_dir_p)
                rec = container_layout.upsert_service(
                    data_dir_p,
                    service_id=service_id,
                    type_id=str(body.get("type_id") or "").strip(),
                    compose_root=str(body.get("compose_root") or "").strip(),
                    compose_files=body.get("compose_files") if isinstance(body.get("compose_files"), list) else [],
                    label=body["label"] if "label" in body else None,
                    allow_replace=False,
                )
            except ValueError as ex:
                self._send(400, {"ok": False, "error": str(ex)})
                return
            except FileNotFoundError as ex:
                self._send(400, {"ok": False, "error": "compose_file_missing", "detail": str(ex)})
                return
            self._send(201, {"ok": True, "service": rec})
            return
        if path == "/v1/container-types":
            try:
                row = container_layout.add_type_row(data_dir_p, body)
            except ValueError as ex:
                self._send(400, {"ok": False, "error": str(ex)[:800]})
                return
            self._send(201, {"ok": True, "type": row})
            return
        if path == "/v1/container-templates/build":
            req_raw = body.get("requirement_ids")
            if not isinstance(req_raw, list):
                req_raw = body.get("requirements")
            if not isinstance(req_raw, list):
                self._send(
                    400,
                    {
                        "ok": False,
                        "error": "invalid_body",
                        "detail": "requirement_ids (or requirements) must be a list of requirement slugs.",
                    },
                )
                return
            ids = [str(x) for x in req_raw]
            out = container_templates.run_template_build(data_dir_p, ids)
            code = 200 if out.get("ok") else 400
            self._send(code, out)
            return
        if path == "/v1/services/forge-llm/start":
            rec, err = _forge_llm_record_or_503()
            if rec is None:
                self._send(503, err or {"ok": False, "error": "forge_llm_not_configured"})
                return
            try:
                out = forge_llm_service.start_for_record(rec)
            except (ValueError, FileNotFoundError) as ex:
                self._send(400, {"ok": False, "error": "invalid_service_record", "detail": str(ex)[:800]})
                return
            code = 200 if out.get("ok") else 502
            merged = dict(out)
            merged["ok"] = bool(out.get("ok"))
            self._send(code, merged)
            return
        if path == "/v1/services/forge-llm/stop":
            rec, err = _forge_llm_record_or_503()
            if rec is None:
                self._send(503, err or {"ok": False, "error": "forge_llm_not_configured"})
                return
            try:
                out = forge_llm_service.stop_for_record(rec)
            except (ValueError, FileNotFoundError) as ex:
                self._send(400, {"ok": False, "error": "invalid_service_record", "detail": str(ex)[:800]})
                return
            code = 200 if out.get("ok") else 502
            merged = dict(out)
            merged["ok"] = bool(out.get("ok"))
            self._send(code, merged)
            return
        m_mig_cancel = re.match(r"^/v1/migrations/([^/]+)/cancel$", path)
        if m_mig_cancel:
            mid = m_mig_cancel.group(1)
            data_dir_p = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            conn = store.connect(self.server.db_path)
            try:
                out = fleet_migrations.cancel_migration_session(
                    conn,
                    self.server.db_path,
                    mid,
                    data_dir=data_dir_p,
                )
            finally:
                conn.close()
            code = 200 if out.get("ok") else 404
            self._send(code, out)
            return
        m_mig_upload_sess = re.match(r"^/v1/migrations/([^/]+)/data-bundle/upload-session$", path)
        if m_mig_upload_sess:
            mid = m_mig_upload_sess.group(1)
            data_dir_p = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            conn = store.connect(self.server.db_path)
            try:
                ok_payload, err_payload = fleet_migrations.start_bundle_upload_session(
                    conn,
                    data_dir_p,
                    mid,
                    sha256=str(body.get("sha256") or ""),
                    total_bytes=int(body.get("total_bytes") or 0),
                    chunk_size=int(body["chunk_size"]) if body.get("chunk_size") is not None else None,
                )
            except (TypeError, ValueError):
                ok_payload, err_payload = None, {"ok": False, "error": "invalid_body"}
            finally:
                conn.close()
            if err_payload is not None:
                err = err_payload.get("error") or "failed"
                code = 404 if err == "not_found" else 400
                self._send(code, err_payload)
                return
            self._send(201, ok_payload or {"ok": True})
            return
        m_mig_finalize = re.match(r"^/v1/migrations/([^/]+)/data-bundle/finalize$", path)
        if m_mig_finalize:
            mid = m_mig_finalize.group(1)
            data_dir_p = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            conn = store.connect(self.server.db_path)
            try:
                ok_payload, err_payload = fleet_migrations.finalize_chunked_bundle(
                    conn,
                    self.server.db_path,
                    data_dir_p,
                    mid,
                )
            finally:
                conn.close()
            if err_payload is not None:
                err = err_payload.get("error") or "failed"
                code = 404 if err == "not_found" else 400
                self._send(code, err_payload)
                return
            self._send(200, ok_payload or {"ok": True})
            return
        m_mig_run = re.match(r"^/v1/migrations/([^/]+)/steps/([^/]+)/run$", path)
        if m_mig_run:
            mid = m_mig_run.group(1)
            step_id = m_mig_run.group(2)
            data_dir_p = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            conn = store.connect(self.server.db_path)
            try:
                ok_payload, err_payload = fleet_migrations.run_migration_step(
                    conn,
                    self.server.db_path,
                    data_dir_p,
                    mid,
                    step_id,
                )
            finally:
                conn.close()
            if err_payload is not None:
                err = err_payload.get("error") or "failed"
                code = 404 if err == "not_found" else 400
                self._send(code, err_payload)
                return
            self._send(200, ok_payload or {"ok": True})
            return
        m = re.match(r"^/v1/jobs/([^/]+)/cancel$", path)
        if m:
            jid = m.group(1)
            ok = runner.cancel(jid)
            conn = store.connect(self.server.db_path)
            try:
                row = store.get_job(conn, jid)
                if row and row["status"] == "running":
                    store.update_job(conn, jid, status="cancelled", stderr=(row.get("stderr") or "") + "\ncancel_requested")
                elif row and row["status"] == "queued":
                    # a queued job (e.g. one still waiting for its workspace upload) is cancelled in the store so it stops
                    # counting as a drain blocker for /v1/admin/upgrade (2026-11-06: a pending_upload job held the
                    # Fleet restart for the full 120 s wait and cancel reported false)
                    if (row.get("meta") or {}).get("workspace_state") == "pending_upload":
                        store.merge_job_meta(conn, jid, {"workspace_state": "cancelled"})
                    store.update_job(conn, jid, status="cancelled", stderr=(row.get("stderr") or "") + "\ncancel_requested_while_queued")
                    workspace_bundle.cleanup_job_workspace(Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve(), jid)
                    ok = True
            finally:
                conn.close()
            self._send(200, {"ok": True, "cancelled": ok})
            return
        m_probe = re.match(r"^/v1/remote-peers/([^/]+)/probe$", path)
        if m_probe:
            data_dir_p = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            out = remote_peers.probe_peer(data_dir_p, m_probe.group(1))
            code = 200 if out.get("ok") else (404 if out.get("error") == "not_found" else 502)
            self._send(code, out)
            return
        if path == "/v1/operator/verify-public-health":
            out = capacity.verify_public_health(
                str(body.get("public_url") or body.get("url") or ""),
                str(body.get("bearer_token") or ""),
            )
            code = 200 if out.get("ok") else 502
            self._send(code, out)
            return
        if path == "/v1/route-table/network-test":
            from fleet_server import route_network_audit

            data_dir_p = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            apply_state = True
            if isinstance(body, dict) and "apply_state" in body:
                apply_state = bool(body.get("apply_state"))
            self._send(200, route_network_audit.run_network_test(data_dir_p, apply_state=apply_state))
            return
        self._send(404, {"ok": False, "error": "not_found"})

    def do_PUT(self) -> None:
        if self._proxy_cold_host("PUT"):
            return
        path = urlparse(self.path).path
        if path.startswith("/v1/"):
            length = int(self.headers.get("Content-Length") or 0)
            # binary upload routes (job workspace, migration data bundles, container-template packages) carry archives far
            # beyond the 2 MiB JSON cap; their handlers consume the cached body via _read_binary_body (read once, never twice)
            binary_put = bool(re.match(r"^/v1/(jobs/[^/]+/workspace|migrations/[^/]+/data-bundle(?:/chunks/\d+)?|container-templates/[^/]+/package)$", path))
            cap = max(2_097_152, workspace_bundle.max_upload_bytes()) if binary_put else 2_097_152
            raw_put = self.rfile.read(length) if 0 < length <= cap else b""
            if length > cap:
                self._send(413, {"ok": False, "error": "body_too_large"})
                return
            if not self._apply_request_guard("PUT", path, raw_put):
                return
            self._cached_request_body = raw_put
        m_edge_cache = re.match(r"^/v1/app-gateways/([^/]+)/edge-cache$", path)
        if m_edge_cache:
            if not self._edge_cache_put_auth(m_edge_cache.group(1)):
                self._send_unauthorized()
                return
            if self._handle_app_gateway("PUT"):
                return
        if (
            not self._auth_ok()
            and not self._market_studio_caller_ok(path, "PUT")
            and not self._cold_storage_caller_ok(path, "PUT")
        ):
            self._send_unauthorized()
            return
        if self._handle_app_gateway("PUT"):
            return
        if path.startswith("/v1/fleet-deployer"):
            from fleet_server.fleet_deployer.http import handle as deployer_handle

            raw_put = getattr(self, "_cached_request_body", b"") or b""
            put_body: dict = {}
            if raw_put.strip():
                try:
                    parsed = json.loads(raw_put.decode("utf-8"))
                    if isinstance(parsed, dict):
                        put_body = parsed
                except json.JSONDecodeError:
                    self._send(400, {"ok": False, "error": "invalid_json"})
                    return
            if deployer_handle(self, "PUT", path, put_body):
                return
        data_dir = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
        if path == "/v1/admin/capacity/policy":
            body = self._read_json()
            saved = capacity_policy.save_policy(data_dir, body if isinstance(body, dict) else {})
            self._send(200, {"ok": True, "policy": saved})
            return
        if path == "/v1/operator/ui-settings":
            body = self._read_json()
            data_dir = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            self._send(200, operator_ui_settings.put_settings(data_dir, body))
            return
        if path == "/v1/route-table":
            body = self._read_json()
            data_dir = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            saved = route_table.save_table(data_dir, body if isinstance(body, dict) else {})
            if not saved.get("ok"):
                self._send(400, saved)
                return
            peers = [
                remote_peers.get_peer(data_dir, str(p.get("id") or ""))
                for p in remote_peers.list_peers(data_dir).get("peers") or []
            ]
            self._send(200, route_table.public_payload(data_dir, [p for p in peers if p]))
            return
        if path == "/v1/operator/dashboard-browser-bearer":
            if not self._auth_ok():
                self._send_unauthorized()
                return
            from fleet_server import dashboard_browser_bearer

            body = self._read_json()
            data_dir = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            try:
                if body.get("clear"):
                    dashboard_browser_bearer.clear_bearer(data_dir)
                else:
                    dashboard_browser_bearer.write_bearer(data_dir, str(body.get("bearer_token") or ""))
            except ValueError:
                self._send(400, {"ok": False, "error": "bearer_token_required"})
                return
            self._send(
                200,
                {
                    "ok": True,
                    "dashboard_bearer_configured": dashboard_browser_bearer.configured(data_dir),
                    "sync_env": str(os.environ.get("FLEET_SYNC_DASHBOARD_BROWSER_BEARER") or "").strip(),
                },
            )
            return
        m_remote_ui = re.match(r"^/v1/remote-peers/([^/]+)/operator/ui-settings$", path)
        if m_remote_ui:
            data_dir_p = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
            peer_id = m_remote_ui.group(1)
            length = int(self.headers.get("Content-Length") or 0)
            raw_put = self.rfile.read(length) if 0 < length <= 2_097_152 else b"{}"
            code, raw, ctype = remote_peers.proxy_json(
                data_dir_p,
                peer_id,
                "/v1/operator/ui-settings",
                method="PUT",
                body=raw_put,
                timeout_s=remote_peers._PROXY_SLOW_TIMEOUT_S,
            )
            self._send_proxy_body(code, raw, ctype)
            return
        m_peer_put = re.match(r"^/v1/remote-peers/([^/]+)$", path)
        if m_peer_put:
            body = self._read_json()
            local_url = body.get("local_url") if isinstance(body, dict) and "local_url" in body else None
            out = remote_peers.upsert_peer(
                data_dir,
                m_peer_put.group(1),
                label=str(body.get("label") or ""),
                base_url=str(body.get("base_url") or ""),
                bearer_token=str(body.get("bearer_token") or ""),
                local_url=None if local_url is None else str(local_url),
            )
            if not out.get("ok"):
                code = 400 if out.get("error") != "not_found" else 404
                self._send(code, out)
                return
            self._send(200, out)
            return
        m_svc_overlay = re.match(r"^/v1/managed-services/([^/]+)/source-overlay$", path)
        if m_svc_overlay:
            if not self._auth_ok():
                self._send_unauthorized()
                return
            raw = self._read_binary_body(64 * 1024 * 1024)
            if len(raw) == 0:
                self._send(
                    400,
                    {"ok": False, "error": "invalid_body", "detail": "empty gzip tarball body"},
                )
                return
            q = parse_qs(urlparse(self.path).query)
            dest_raw = (q.get("dest_root") or [""])[0].strip()
            dest_root = Path(dest_raw).expanduser() if dest_raw else None
            sid = m_svc_overlay.group(1)
            out = service_source_overlay.apply_source_overlay(sid, raw, dest_root=dest_root)
            if out.get("ok") and sid in ("market-studio", "market-studio-dev"):
                forge_market_source_overlay.clear_hosted_data_plane_pref()
            code = 200 if out.get("ok") else 400
            self._send(code, out)
            return
        if path == "/v1/admin/forge-market-source-overlay":
            raw = self._read_binary_body(64 * 1024 * 1024)
            if len(raw) == 0:
                self._send(
                    400,
                    {"ok": False, "error": "invalid_body", "detail": "empty gzip tarball body"},
                )
                return
            q = parse_qs(urlparse(self.path).query)
            dest_raw = (q.get("dest_root") or [""])[0].strip()
            dest_root = Path(dest_raw).expanduser() if dest_raw else None
            out = service_source_overlay.apply_source_overlay("market-studio", raw, dest_root=dest_root)
            if out.get("ok"):
                forge_market_source_overlay.clear_hosted_data_plane_pref()
            code = 200 if out.get("ok") else 400
            self._send(code, out)
            return
        m_mig_bundle = re.match(r"^/v1/migrations/([^/]+)/data-bundle$", path)
        if m_mig_bundle:
            mid = m_mig_bundle.group(1)
            conn = store.connect(self.server.db_path)
            try:
                row = store.get_migration(conn, mid)
            finally:
                conn.close()
            max_up = fleet_migrations.max_migration_bundle_upload_bytes(row)
            raw = self._read_binary_body(max_up)
            if len(raw) == 0:
                self._send(
                    400,
                    {
                        "ok": False,
                        "error": "invalid_body",
                        "detail": "empty or oversized body (check Content-Length)",
                    },
                )
                return
            body_sha = hashlib.sha256(raw).hexdigest()
            hdr_sha = (self.headers.get("X-Migration-Bundle-Sha256") or "").strip().lower()
            if hdr_sha and hdr_sha != body_sha:
                self._send(
                    400,
                    {
                        "ok": False,
                        "error": "bundle_sha256_mismatch",
                        "detail": "X-Migration-Bundle-Sha256 does not match request body digest",
                    },
                )
                return
            conn = store.connect(self.server.db_path)
            try:
                ok_payload, err_payload = fleet_migrations.upload_data_bundle(
                    conn,
                    self.server.db_path,
                    data_dir,
                    mid,
                    raw,
                )
            finally:
                conn.close()
            if err_payload is not None:
                err = err_payload.get("error") or "failed"
                code = 404 if err == "not_found" else 400
                self._send(code, err_payload)
                return
            self._send(200, ok_payload or {"ok": True})
            return
        m_mig_chunk = re.match(r"^/v1/migrations/([^/]+)/data-bundle/chunks/(\d+)$", path)
        if m_mig_chunk:
            mid = m_mig_chunk.group(1)
            chunk_index = int(m_mig_chunk.group(2))
            max_up = fleet_migrations.max_chunk_upload_bytes()
            raw = self._read_binary_body(max_up)
            if len(raw) == 0:
                self._send(
                    400,
                    {
                        "ok": False,
                        "error": "invalid_body",
                        "detail": "empty or oversized chunk body",
                    },
                )
                return
            conn = store.connect(self.server.db_path)
            try:
                ok_payload, err_payload = fleet_migrations.upload_bundle_chunk(
                    conn,
                    data_dir,
                    mid,
                    chunk_index,
                    raw,
                )
            finally:
                conn.close()
            if err_payload is not None:
                err = err_payload.get("error") or "failed"
                code = 404 if err == "not_found" else 400
                self._send(code, err_payload)
                return
            self._send(200, ok_payload or {"ok": True})
            return
        m_job_ws = re.match(r"^/v1/jobs/([^/]+)/workspace$", path)
        if m_job_ws:
            jid = m_job_ws.group(1)
            max_up = workspace_bundle.max_upload_bytes()
            raw = self._read_binary_body(max_up)
            if len(raw) == 0:
                self._send(
                    400,
                    {"ok": False, "error": "invalid_body", "detail": "empty or oversized body (check Content-Length)"},
                )
                return
            body_sha = hashlib.sha256(raw).hexdigest()
            hdr_sha = (self.headers.get("X-Workspace-Archive-Sha256") or "").strip().lower()
            if hdr_sha and hdr_sha != body_sha:
                self._send(
                    400,
                    {
                        "ok": False,
                        "error": "archive_sha256_mismatch",
                        "detail": "X-Workspace-Archive-Sha256 does not match request body digest",
                    },
                )
                return
            conn = store.connect(self.server.db_path)
            try:
                row = store.get_job(conn, jid)
                if row is None:
                    self._send(404, {"ok": False, "error": "not_found"})
                    return
                if str(row.get("status") or "") != "queued":
                    self._send(409, {"ok": False, "error": "job_not_queued"})
                    return
                meta = dict(row.get("meta") or {})
                if not meta.get("workspace_upload_required"):
                    self._send(400, {"ok": False, "error": "workspace_not_requested"})
                    return
                if meta.get("workspace_state") != "pending_upload":
                    self._send(409, {"ok": False, "error": "workspace_already_uploaded"})
                    return
                prof = workspace_bundle.profile_for_meta(meta)
                manifest_required = bool(meta.get("workspace_manifest_required"))
                unc, sha256_hex, err, m_ver, m_schema = workspace_bundle.extract_archive_simple(
                    raw,
                    data_dir=data_dir,
                    job_id=jid,
                    profile=prof,
                    manifest_required=manifest_required,
                )
                if err:
                    self._send(400, {"ok": False, "error": "extract_failed", "detail": err})
                    return
                patch = {
                    "workspace_state": "ready",
                    "workspace_sha256": sha256_hex,
                    "workspace_upload_bytes": len(raw),
                    "workspace_uncompressed_bytes": unc,
                    "workspace_manifest_files_verified": m_ver,
                }
                if m_schema is not None:
                    patch["workspace_manifest_schema_version"] = m_schema
                store.merge_job_meta(conn, jid, patch)
            finally:
                conn.close()
            runner.spawn(self.server.db_path, jid)
            self._send(
                200,
                {
                    "ok": True,
                    "id": jid,
                    "workspace_state": "ready",
                    "workspace_sha256": body_sha,
                    "workspace_upload_bytes": len(raw),
                    "workspace_uncompressed_bytes": unc,
                    "manifest_files_verified": m_ver,
                    "manifest_schema_version": m_schema,
                },
            )
            return

        m_tpl_pkg = re.match(r"^/v1/container-templates/([^/]+)/package$", path)
        if m_tpl_pkg:
            rid_raw = m_tpl_pkg.group(1)
            max_up = container_templates.max_template_package_upload_bytes()
            raw = self._read_binary_body(max_up)
            if len(raw) == 0:
                self._send(
                    400,
                    {
                        "ok": False,
                        "error": "invalid_body",
                        "detail": "empty or oversized body (check Content-Length against FLEET_TEMPLATE_PACKAGE_UPLOAD_MAX_BYTES)",
                    },
                )
                return
            body_sha = hashlib.sha256(raw).hexdigest()
            hdr_sha = (self.headers.get("X-Template-Package-Sha256") or "").strip().lower()
            if hdr_sha and hdr_sha != body_sha:
                self._send(
                    400,
                    {
                        "ok": False,
                        "error": "archive_sha256_mismatch",
                        "detail": "X-Template-Package-Sha256 does not match request body digest",
                    },
                )
                return
            q = parse_qs(urlparse(self.path).query)
            title = (q.get("title") or [""])[0]
            notes = (q.get("notes") or [""])[0]
            replace_raw = (q.get("replace") or ["1"])[0].strip().lower()
            replace = replace_raw not in ("0", "false", "no")
            out = container_templates.apply_requirement_template_package(
                data_dir,
                rid_raw,
                raw,
                title=title,
                notes=notes,
                replace=replace,
            )
            if not out.get("ok"):
                err = str(out.get("error") or "failed")
                code = 409 if err == "template_exists" else 400
                self._send(code, out)
                return
            self._send(200, out)
            return

        body = self._read_json()
        data_dir_p = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
        container_layout.ensure_layout(data_dir_p)

        if path == "/v1/container-types":
            try:
                container_layout.save_types_document(data_dir_p, body)
            except ValueError as ex:
                self._send(400, {"ok": False, "error": str(ex)[:800]})
                return
            self._send(200, container_layout.types_api_payload(data_dir_p))
            return
        if path == "/v1/container-templates":
            try:
                container_templates.save_requirement_templates(data_dir_p, body)
            except ValueError as ex:
                self._send(400, {"ok": False, "error": str(ex)[:800]})
                return
            self._send(200, container_templates.templates_api_payload(data_dir_p))
            return
        m_ct = re.match(r"^/v1/container-types/([^/]+)$", path)
        if m_ct:
            try:
                row = container_layout.update_type_row(data_dir_p, m_ct.group(1), body)
            except FileNotFoundError:
                self._send(404, {"ok": False, "error": "not_found"})
                return
            except ValueError as ex:
                self._send(400, {"ok": False, "error": str(ex)[:800]})
                return
            self._send(200, {"ok": True, "type": row})
            return
        m = re.match(r"^/v1/container-services/([^/]+)$", path)
        if not m:
            self._send(404, {"ok": False, "error": "not_found"})
            return
        try:
            rec = container_layout.update_service(data_dir_p, m.group(1), body)
        except FileNotFoundError:
            self._send(404, {"ok": False, "error": "not_found"})
            return
        except (ValueError, OSError) as ex:
            self._send(400, {"ok": False, "error": "update_failed", "detail": str(ex)[:1200]})
            return
        self._send(200, {"ok": True, "service": rec})

    def do_DELETE(self) -> None:
        if self._proxy_cold_host("DELETE"):
            return
        path = urlparse(self.path).path
        if path.startswith("/v1/"):
            if not self._apply_request_guard("DELETE", path, b""):
                return
        if (
            not self._auth_ok()
            and not self._market_studio_caller_ok(path, "DELETE")
            and not self._cold_storage_caller_ok(path, "DELETE")
        ):
            self._send_unauthorized()
            return
        if self._handle_app_gateway("DELETE"):
            return
        if path.startswith("/v1/fleet-deployer"):
            from fleet_server.fleet_deployer.http import handle as deployer_handle

            if deployer_handle(self, "DELETE", path):
                return
        m_sess_del = re.match(r"^/v1/auth/session/([^/]+)$", path)
        if m_sess_del:
            from fleet_server import fleet_sessions

            conn = store.connect(self.server.db_path)
            try:
                ok = fleet_sessions.revoke_session(conn, m_sess_del.group(1))
            finally:
                conn.close()
            self._send(200 if ok else 404, {"ok": ok})
            return
        if self._handle_environments("DELETE"):
            return
        data_dir_p = Path(str(getattr(self.server, "fleet_data_dir", ".") or ".")).resolve()
        container_layout.ensure_layout(data_dir_p)
        m_peer_del = re.match(r"^/v1/remote-peers/([^/]+)$", path)
        if m_peer_del:
            out = remote_peers.delete_peer(data_dir_p, m_peer_del.group(1))
            code = 200 if out.get("ok") else 404
            self._send(code, out)
            return
        m_ct = re.match(r"^/v1/container-types/([^/]+)$", path)
        if m_ct:
            conn = store.connect(self.server.db_path)
            try:
                ok, detail = container_layout.delete_type_row(data_dir_p, m_ct.group(1), conn)
            finally:
                conn.close()
            if not ok:
                if detail == "not_found":
                    self._send(404, {"ok": False, "error": "not_found"})
                elif detail in ("reserved_type_id", "running_jobs_for_container_class", "services_referencing_type"):
                    self._send(409, {"ok": False, "error": detail})
                else:
                    self._send(400, {"ok": False, "error": detail})
                return
            self._send(200, {"ok": True, "detail": detail})
            return
        mfa_del = re.match(r"^/v1/fleet-apps/([^/]+)$", path)
        if mfa_del:
            try:
                fleet_apps.uninstall(data_dir_p, mfa_del.group(1))
            except ValueError as ex:
                code = 404 if "not_installed" in str(ex) else 400
                self._send(code, {"ok": False, "error": str(ex)[:800]})
                return
            self._send(200, {"ok": True, "id": mfa_del.group(1)})
            return
        m_rollout_slot = re.match(r"^/v1/managed-services/([^/]+)/rollout-slot$", path)
        if m_rollout_slot:
            from fleet_server import rollout_slot

            sid = m_rollout_slot.group(1)
            rollout_slot.release(sid, "")
            self._send(200, {"ok": True, "service_id": sid, "released": True})
            return
        m_rollout_clear = re.match(r"^/v1/managed-services/([^/]+)/maintenance-status$", path)
        if m_rollout_clear:
            self._send(200, rollout_status.clear_rollout_status(m_rollout_clear.group(1)))
            return
        m = re.match(r"^/v1/container-services/([^/]+)$", path)
        if not m:
            self._send(404, {"ok": False, "error": "not_found"})
            return
        ok, detail = container_layout.delete_service(data_dir_p, m.group(1))
        if not ok:
            if detail == "not_found":
                self._send(404, {"ok": False, "error": "not_found"})
            elif detail == "stop_service_first":
                self._send(409, {"ok": False, "error": detail})
            else:
                self._send(400, {"ok": False, "error": detail})
            return
        self._send(200, {"ok": True, "detail": detail})


def main() -> None:
    ap = argparse.ArgumentParser(description="Forge Fleet HTTP server")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=18765)
    ap.add_argument(
        "--data-dir",
        type=Path,
        default=Path(os.environ.get("FLEET_DATA_DIR") or ".fleet-data"),
        help="Directory for fleet.sqlite",
    )
    args = ap.parse_args()
    data_dir: Path = args.data_dir.resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "fleet.sqlite"
    token = str(os.environ.get("FLEET_BEARER_TOKEN") or "").strip()
    force_bearer = str(os.environ.get("FLEET_ENFORCE_BEARER") or "").strip().lower() in (
        "1",
        "true",
        "yes",
    )
    loopback_only = _loopback_bind_only(args.host)
    loopback_skips_auth = bool(token) and loopback_only and not force_bearer

    conn = store.connect(db_path)
    conn.close()
    container_layout.ensure_layout(data_dir)

    def _telemetry_rollup_bg() -> None:
        try:
            c = store.connect(db_path)
            try:
                if telemetry_rollup.gaps_remain(c):
                    telemetry_rollup.run_full_backfill(c, batch_size=100, pause_s=0.25)
            finally:
                c.close()
        except (OSError, RuntimeError, sqlite3.Error) as ex:
            print(f"[fleet] telemetry rollup backfill skipped: {ex}", file=sys.stderr)

    threading.Thread(
        target=_telemetry_rollup_bg,
        name="fleet-telemetry-rollup",
        daemon=True,
    ).start()
    if container_templates.prefetch_template_images_enabled():

        def _prefetch_templates_bg() -> None:
            container_templates.prefetch_requirement_template_images(data_dir)

        threading.Thread(
            target=_prefetch_templates_bg,
            name="fleet-template-prefetch",
            daemon=True,
        ).start()
    from fleet_server import presence as fleet_presence

    fleet_presence.start_loops(db_path, data_dir)
    space_guardian.run_startup_gc(data_dir, db_path)
    space_guardian.start_guardian(data_dir, db_path)
    memory_guardian.start_guardian(data_dir, db_path)

    from fleet_server import peer_links, request_guard, security_agent

    request_guard.load_canary_and_rotated(data_dir)
    peer_links.start_hourly_probes(db_path, data_dir, token)
    security_agent.start_agent(db_path, data_dir)
    weak = str(os.environ.get("FLEET_BEARER_TOKEN") or "").strip()
    if weak and len(weak) < 24:
        print("[fleet] WARN: FLEET_BEARER_TOKEN is short; use a high-entropy secret in production", file=sys.stderr)

    httpd = ThreadingHTTPServer((args.host, args.port), FleetHandler)
    httpd.db_path = db_path
    httpd.fleet_data_dir = str(data_dir)
    httpd.listen_host = str(args.host)
    httpd.expected_token = token
    httpd.loopback_bind_skips_auth = loopback_skips_auth
    httpd.fleet_started_epoch = time.time()
    httpd.fleet_started_utc = datetime.now(UTC).isoformat()
    if loopback_skips_auth:
        auth_note = "off (loopback bind — bearer not required; set FLEET_ENFORCE_BEARER=1 to force)"
    elif token:
        auth_note = "bearer"
    else:
        auth_note = "disabled (no FLEET_BEARER_TOKEN)"
    print(f"[fleet] http://{args.host}:{args.port}/  db={db_path} auth={auth_note}")
    lifecycle.mark_startup_ready()

    import signal

    def _graceful_stop(signum: int, _frame: object) -> None:
        lifecycle.set_draining(True)
        lifecycle.wait_proxy_drain(lifecycle.stop_grace_sec())
        threading.Thread(target=httpd.shutdown, name="fleet-graceful-shutdown", daemon=True).start()

    signal.signal(signal.SIGTERM, _graceful_stop)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()

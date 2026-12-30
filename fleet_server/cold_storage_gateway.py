"""Cold storage through the Fleet API gateway.

``cold.forgedc.net`` stays the public cold-storage hostname. On Mercury, Fleet
can accept that Host and proxy to the loopback origin. The same origin is also
registered as ``/v1/app-gateways/cold-storage``. Data-plane tokens stay on the
caller; Fleet forwards ``Authorization`` and does not inject a Fleet bearer.
"""

from __future__ import annotations

from typing import Any

from fleet_server import app_gateway

COLD_HOSTS = frozenset({"cold.forgedc.net"})
COLD_SERVICE_ID = "cold-storage"
COLD_UPSTREAM = "http://127.0.0.1:9798"


def request_host(headers: Any) -> str:
    raw = str(headers.get("Host") or headers.get("host") or "").strip().lower()
    return raw.split(":", 1)[0]


def is_cold_host(headers: Any) -> bool:
    return request_host(headers) in COLD_HOSTS


def is_cold_gateway_path(path: str) -> bool:
    bare = str(path or "")
    return bare == f"/v1/app-gateways/{COLD_SERVICE_ID}" or bare.startswith(
        f"/v1/app-gateways/{COLD_SERVICE_ID}/"
    )


def cold_gateway_health_path(path: str) -> bool:
    return str(path or "") in {
        f"/v1/app-gateways/{COLD_SERVICE_ID}/v1/health",
        f"/v1/app-gateways/{COLD_SERVICE_ID}/health",
    }


def caller_has_authorization(headers: Any) -> bool:
    return bool(str(headers.get("Authorization") or headers.get("authorization") or "").strip())


def origin_record() -> dict[str, Any]:
    return {
        "service_id": COLD_SERVICE_ID,
        "upstream": COLD_UPSTREAM,
        "inject_bearer": False,
        "upstream_bearer": "",
    }


def proxy_origin(
    *,
    method: str,
    path: str,
    query: str,
    headers: Any,
    body: bytes,
) -> tuple[int, dict[str, str], bytes]:
    return app_gateway.proxy(
        origin_record(),
        method=method,
        rest_path=path,
        query=query,
        req_headers=headers,
        body=body,
        forward_client_auth=True,
        inject_upstream_bearer=False,
    )

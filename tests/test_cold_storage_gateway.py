"""Cold storage Host and Fleet gateway helpers."""

from fleet_server import cold_storage_gateway


def test_cold_host_and_gateway_paths() -> None:
    assert cold_storage_gateway.is_cold_host({"Host": "cold.forgedc.net"})
    assert cold_storage_gateway.is_cold_host({"host": "cold.forgedc.net:443"})
    assert not cold_storage_gateway.is_cold_host({"Host": "mercury.forgedc.net"})
    assert cold_storage_gateway.is_cold_gateway_path("/v1/app-gateways/cold-storage/v1/health")
    assert cold_storage_gateway.cold_gateway_health_path("/v1/app-gateways/cold-storage/v1/health")
    assert cold_storage_gateway.caller_has_authorization({"Authorization": "Bearer data-token"})
    rec = cold_storage_gateway.origin_record()
    assert rec["upstream"] == "http://127.0.0.1:9798"
    assert rec["inject_bearer"] is False

"""The gateway registration runs on the host after a rollout that sourced the app container's .env."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def test_container_fleet_url_is_mapped_back_to_loopback(tmp_path: Path) -> None:
    root = tmp_path / "forge-fleet"
    (root / "scripts").mkdir(parents=True)
    for name in ("register-market-studio-env-gateway.sh", "register-market-studio-edge-cache.sh"):
        shutil.copy(REPO / "scripts" / name, root / "scripts" / name)
    (root / "fleet_server").symlink_to(REPO / "fleet_server")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    market = tmp_path / "forge-market"
    package = market / "src" / "forge_market" / "operator"
    package.mkdir(parents=True)
    (market / "src" / "forge_market" / "__init__.py").write_text("")
    (package / "__init__.py").write_text("")
    (package / "fleet_edge_cache.py").write_text("def registration_body():\n    return {'paths': []}\n")
    calls = tmp_path / "calls.txt"
    stub = bin_dir / "curl"
    stub.write_text(f'#!/usr/bin/env bash\nprintf "%s\\n" "${{@: -1}}" >> "{calls}"\necho "{{}}"\n')
    stub.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "FORGE_FLEET_BASE_URL": "http://host.docker.internal:18766",
        "FORGE_FLEET_BEARER_TOKEN": "test-token",
        "FORGE_MARKET_STUDIO_ROOT": str(tmp_path / "compose"),
        "FORGE_MARKET_ROOT": str(market),
        "FORGE_MARKET_ENV": "prod",
    }
    done = subprocess.run(
        ["bash", str(root / "scripts" / "register-market-studio-env-gateway.sh")],
        env=env, capture_output=True, text=True, timeout=60, check=False,
    )
    assert done.returncode == 0, done.stderr
    urls = [line for line in calls.read_text().splitlines() if line.startswith("http")]
    assert urls and all(url.startswith("http://127.0.0.1:18766/") for url in urls), urls
    assert any(url.endswith("/v1/app-gateways/market-studio") for url in urls)
    assert any(url.endswith("/v1/app-gateways/market-studio/edge-cache") for url in urls)
    assert "host.docker.internal" not in done.stdout


def test_edge_cache_skips_when_the_checkout_has_no_rules(tmp_path: Path) -> None:
    market = tmp_path / "forge-market"
    (market / "src" / "forge_market").mkdir(parents=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "curl").write_text("#!/usr/bin/env bash\nexit 99\n")
    (bin_dir / "curl").chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "FORGE_FLEET_BEARER_TOKEN": "test-token",
        "FORGE_MARKET_ROOT": str(market),
    }
    root = tmp_path / "forge-fleet"
    (root / "scripts").mkdir(parents=True)
    shutil.copy(REPO / "scripts" / "register-market-studio-edge-cache.sh", root / "scripts")
    done = subprocess.run(
        ["bash", str(root / "scripts" / "register-market-studio-edge-cache.sh"), "market-studio"],
        env=env, capture_output=True, text=True, timeout=60, check=False,
    )
    assert done.returncode == 0 and "skip:" in done.stdout, done.stdout + done.stderr


def test_packaged_rollout_scripts_ship_the_scripts_they_call() -> None:
    build = (REPO / "packaging" / "scripts" / "build-debs.sh").read_text()
    block = build[build.index("for rollout_script in"):]
    packaged = set(re.findall(r"([\w.-]+\.sh)", block[: block.index("; do")]))
    missing = {
        f"{name} -> {called}"
        for name in packaged
        if (REPO / "scripts" / name).is_file()
        for called in re.findall(r'bash "\$ROOT/scripts/([\w.-]+\.sh)"', (REPO / "scripts" / name).read_text())
        if called not in packaged
    }
    assert not missing, sorted(missing)

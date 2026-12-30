# Granite Market Studio host edge plane

Session-bound **TradingView** harvest runs on the **Granite Fleet host OS**, not inside `market-app`.

**Workstation-only (not Granite):** Flex Playwright ensure (operator Edge). IB Gateway runs on Mercury. Studio reaches it only through Granite.

## Components

| Component | Install | Loopback |
|-----------|---------|----------|
| Dedicated Edge + CDP | `forge-market/scripts/granite/install-granite-edge-plane.sh` | `:9222` |
| Daily scheduler | `forge-fleet/scripts/install-granite-market-scheduler.sh` | calls app gateway |

Profile path default: `~/.config/microsoft-edge-granite-market` — **never** copy the laptop operator Edge tree.

## Container connectivity

`compose.granite.yaml` sets:

- `FORGE_MARKET_CDP_URL=http://host.docker.internal:9222` — TradingView harvest from container attach to host CDP
- Flex HTTP tokens in `.env` — unattended Flex sync only (no Gateway)

## First-time login

1. Start Edge unit: `systemctl --user start forge-market-granite-edge.service`
2. Open Fleet CDP stream for the Granite profile and sign into TradingView
3. Set Flex/LLM secrets in `deploy/forge-market-studio/.env` and restart `market-app`

**IB Gateway:** log in `gw1` on Mercury. Studio live IBKR routes relay to Granite. Granite calls `https://mercury.forgedc.net/v1/app-gateways/ibgw` with the Granite service bearer after checking the `info@autowww.org` session.

**Flex Client Portal setup:** use Studio Flex ensure on the **laptop** operator Edge.

## Reference

- ADR v2: `forge-market/docs/design/edge-sync-cloud-adr.md`
- Cutover: [granite-market-studio-cutover.md](granite-market-studio-cutover.md)

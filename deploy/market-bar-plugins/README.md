# Market bar GET plugins on Mercury

Two independent services:

- Yahoo: host port `19811`, gateway slug `market-bars-yahoo`
- TradingView: host port `19812`, gateway slug `market-bars-tradingview`

Code comes from the `forge-market` git checkout. The TradingView session file is configuration, not source.

Register gateways after the containers are up:

```bash
FORGE_FLEET_BASE_URL=https://mercury.forgedc.net \
  ./scripts/register-market-bar-plugin-gateways.sh
```

Do not roll these out until the operator asks.

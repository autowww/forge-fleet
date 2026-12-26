#!/usr/bin/env node
/**
 * Verify Settings → Routing → Test local network on Granite (LAN admin URL).
 * Env: FLEET_BEARER_TOKEN, FLEET_ADMIN_BASE_URL (default http://192.168.50.242:18767)
 */
import { chromium } from "playwright";

const adminBase = (process.env.FLEET_ADMIN_BASE_URL || "http://192.168.50.242:18767").replace(/\/$/, "");
const token = (process.env.FLEET_BEARER_TOKEN || "").trim();
const expectPeer = (process.env.FLEET_LAN_TEST_PEER_ID || "mercury").trim();

if (!token) {
  console.error("missing FLEET_BEARER_TOKEN");
  process.exit(2);
}

const browser = await chromium.launch({ headless: true });
const page = await browser.newPage();
await page.addInitScript(
  ({ t }) => {
    localStorage.setItem("forgeFleetAdminToken", t);
    localStorage.setItem("fleet_welcome_seen_v1", "1");
  },
  { t: token },
);

await page.goto(`${adminBase}/admin/`, { waitUntil: "domcontentloaded" });
await page.locator("#fleet-version-line").waitFor({ state: "visible", timeout: 90_000 });

await page.getByRole("button", { name: "Settings…" }).click();
await page.locator("#fleet-connect-wizard-offcanvas").waitFor({ state: "visible" });
await page.locator("#fleet-connect-wizard-steps [data-fleet-settings-tab='routing']").click();
await page.locator("#fleet-route-network-test").click();

const modal = page.locator("#fleet-local-network-test-modal");
await modal.waitFor({ state: "visible" });
const body = page.locator("#fleet-local-network-test-body");
await body.waitFor({ state: "visible" });

for (let i = 0; i < 45; i++) {
  const html = await body.innerHTML();
  if (html.includes("ready local") && !html.includes("Running probes")) {
    break;
  }
  await page.waitForTimeout(1000);
}

const text = await body.innerText();
if (!text.includes("ready local")) {
  console.error("modal missing ready local:\n", text.slice(0, 2000));
  await browser.close();
  process.exit(1);
}
if (!text.toLowerCase().includes(expectPeer)) {
  console.error(`modal missing peer ${expectPeer}`);
  await browser.close();
  process.exit(1);
}

const routeRes = await fetch(`${adminBase}/v1/route-table`, {
  headers: { Authorization: `Bearer ${token}`, Accept: "application/json" },
});
const routeJson = await routeRes.json();
const mercury = (routeJson.peers || []).find((p) => p.id === expectPeer);
if (!mercury || mercury.active_path !== "local") {
  console.error("route-table peer not on local path:", mercury);
  await browser.close();
  process.exit(1);
}

console.log(`OK: UI network test shows ${expectPeer} ready local; active_path=local`);
await browser.close();
process.exit(0);
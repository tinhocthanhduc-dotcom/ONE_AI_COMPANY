import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { clientIp } from "./app/lib/clientip.mjs";

const file = readFileSync(new URL("../../infra/tunnel.compose.yaml", import.meta.url), "utf8");

test("ONE-092: tunnel file pins cloudflared, needs a token and exposes only web", () => {
  assert.match(file, /image: cloudflare\/cloudflared:\d{4}\.\d+\.\d+@sha256:[0-9a-f]{64}\n/);
  assert.doesNotMatch(file, /:latest/);
  assert.match(file, /TUNNEL_TOKEN: \$\{ONE_TUNNEL_TOKEN:\?/);
  const services = file.split("\nnetworks:\n")[0];
  assert.deepEqual([...services.matchAll(/^ {2}(\w+):$/gm)].map((m) => m[1]), ["web", "cloudflared"]);
  assert.doesNotMatch(file, /ports:/);
});

test("ONE-092: web trusts X-Forwarded-For only from cloudflared's fixed address", () => {
  const trusted = file.match(/WEB_TRUSTED_PROXIES: (\S+)/)[1];
  assert.match(file, new RegExp(`ipv4_address: ${trusted.replaceAll(".", "\\.")}\\n`));
  assert.equal(clientIp(trusted, "203.0.113.9", trusted), "203.0.113.9");
  assert.equal(clientIp("172.31.250.3", "203.0.113.9", trusted), "172.31.250.3"); // any other peer: its own address
});

test("ONE-093: web and cloudflared both have fixed, different addresses on edge", () => {
  const addrs = [...file.matchAll(/ipv4_address: (\S+)/g)].map((m) => m[1]);
  assert.equal(addrs.length, 2);
  assert.notEqual(addrs[0], addrs[1]);
  assert.match(file, /web:\n(?:.*\n)*?\s+ipv4_address: 172\.31\.250\.3\n/);
});

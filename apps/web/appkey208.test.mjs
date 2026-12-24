import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { appGates, appKey } from "./app/lib/forms.mjs";

const KEY = "tdai_" + "A1b2C3d4E5f6G7h8I9j0";
const form = (o) => { const f = new FormData(); for (const [k, v] of Object.entries(o)) f.set(k, v); return f; };

test("NC-208-06 app key form: gate and tdai_ key only", () => {
  const base = { host: "thanhduc-api", port: "8000", secret: ` ${KEY} ` };
  assert.deepEqual(appKey(form(base)), { host: "thanhduc-api", port: 8000, secret: KEY });
  for (const bad of [{ host: "" }, { host: "a b" }, { port: "x" }, { port: "" }, { secret: "" }, { secret: "tdai_short" }, { secret: "sk-" + "x".repeat(30) }])
    assert.equal(appKey(form({ ...base, ...bad })), null, JSON.stringify(bad));
});

test("NC-208-07 gates: one per host:port, refused keys counted from the latest run", () => {
  const src = (host, last_run) => ({ kind: "thanhduc_api", config: { host, port: 8000 }, last_run });
  assert.deepEqual(appGates([src("a", { status: "failed", error_code: "provider_auth_failed" }), src("a", { status: "queued" }), src("a", null),
    src("b", { status: "failed", error_code: "provider_unavailable" }), { kind: "kiotviet", config: { retailer: "x" } }, { kind: "thanhduc_api" }]),
  [{ key: "a:8000", host: "a", port: 8000, sources: 3, rejected: 1 }, { key: "b:8000", host: "b", port: 8000, sources: 1, rejected: 0 }]);
});

test("NC-208-08 pages: owner-only password field, refused keys named apart from late sources", () => {
  const page = readFileSync("app/sources/page.js", "utf8");
  assert.match(page, /\{owner \? \(\s*<form method="post" action="\/actions\/source-app-key" autoComplete="off">/);
  assert.match(page, /name="secret" type="password"/);
  const metrics = readFileSync("app/metrics/page.js", "utf8");
  assert.match(metrics, /number\(data\.sources_key_rejected\) \? \(/);
  assert.match(metrics, /fmt\(data\.sources_stale_other\)\} nguồn chậm/);
});

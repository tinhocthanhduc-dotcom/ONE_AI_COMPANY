import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { test } from "node:test";
import { POST } from "./app/actions/source-app-key/route.js";
import { allowedDelete, allowedPatch, allowedPost, allowedUpload } from "./app/lib/api.mjs";

const TOKEN = "abcdefghijklmnopqrstuvwxyz0123456789_-AB";
const ID = "0f94c31d-d6d3-4df8-beed-24270aff119d";
const KEY = "tdai_" + "A1b2C3d4E5f6G7h8I9j0";

async function submit(fields, status, body) {
  const form = new FormData();
  for (const [k, v] of Object.entries(fields)) form.set(k, v);
  const calls = [];
  const original = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    calls.push([String(url).replace(/^https?:\/\/[^/]+/, ""), init.method, JSON.parse(init.body)]);
    return { ok: status === 200, status, json: async () => body };
  };
  try {
    const r = await POST({ headers: new Headers({ origin: "http://localhost:3000", host: "localhost:3000" }),
      cookies: { get: () => ({ value: TOKEN }) }, formData: async () => form });
    return { location: r.headers.get("location"), calls };
  } finally {
    globalThis.fetch = original;
  }
}

test("NC-210-01 the app key form reaches the API and reports its answer", async () => {
  const fields = { host: "thanhduc-api", port: "8000", secret: KEY };
  const all = await submit(fields, 200, { sources: 12, queued: 12 });
  assert.equal(all.location, "/sources?ok=app_key");
  assert.deepEqual(all.calls, [["/org/data-sources/app-key", "POST", { host: "thanhduc-api", port: 8000, secret: KEY }]]);
  assert.equal((await submit(fields, 200, { sources: 12, queued: 11 })).location, "/sources?ok=app_key_partial");
  assert.equal((await submit(fields, 403)).location, "/sources?error=forbidden");
  const bad = await submit({ ...fields, secret: "x" }, 200, {});
  assert.deepEqual(bad, { location: "/sources?error=input", calls: [] });
});

// A path missing from the allowlist throws before the request, which the browser sees as HTTP 500.
test("NC-210-02 every API path written in an action route is on the web allowlist", () => {
  const allowed = { apiPost: allowedPost, apiPatch: allowedPatch, apiDelete: allowedDelete, apiUpload: allowedUpload };
  let seen = 0;
  for (const dir of readdirSync("app/actions")) {
    const source = readFileSync(`app/actions/${dir}/route.js`, "utf8");
    for (const [, call, , path] of source.matchAll(/\b(apiPost|apiPatch|apiDelete|apiUpload)\((["`])(.+?)\2/g)) {
      seen += 1;
      assert.equal(allowed[call](path.replace("${entity}", "orders").replace(/\$\{[^}]+\}/g, ID)), true, `${dir}: ${call} ${path}`);
    }
  }
  assert.ok(seen >= 40, `only ${seen} paths found`);
});

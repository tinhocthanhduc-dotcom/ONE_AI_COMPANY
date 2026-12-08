import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { POST } from "./app/actions/budget-limit/route.js";
import { allowedPatch, allowedPost, apiPatch } from "./app/lib/api.mjs";
import { monthRange } from "./app/lib/forms.mjs";

const TOKEN = "abcdefghijklmnopqrstuvwxyz0123456789_-AB";
const ID = "0f94c31d-d6d3-4df8-beed-24270aff119d";

function request(fields, origin = "http://localhost:3000") {
  const form = new FormData();
  for (const [k, v] of Object.entries(fields)) form.set(k, v);
  return { headers: new Headers({ origin, host: "localhost:3000" }), cookies: { get: () => ({ value: TOKEN }) }, formData: async () => form };
}

async function submit(fields, status = 200, origin) {
  const calls = [];
  const original = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    calls.push([String(url).replace(/^https?:\/\/[^/]+/, ""), init?.method, init?.body]);
    return { ok: status === 200, status, json: async () => ({}) };
  };
  try {
    const response = await POST(request(fields, origin));
    return { location: response.headers.get("location"), status: response.status, calls };
  } finally {
    globalThis.fetch = original;
  }
}

test("NC-026-02 budget limit: PATCH only the budget path, positive whole đồng", async () => {
  const ok = await submit({ budget_id: ID, limit: "150000" });
  assert.equal(ok.location, "/costs?ok=1");
  assert.deepEqual(ok.calls, [[`/org/budgets/${ID}`, "PATCH", JSON.stringify({ limit_minor: 150000 })]]);
  for (const limit of ["0", "-1", "1.5", "abc", "", "1000000001"]) {
    const r = await submit({ budget_id: ID, limit });
    assert.equal(r.location, "/costs?error=input", limit);
    assert.equal(r.calls.length, 0, limit);
  }
  assert.equal((await submit({ budget_id: "../agents", limit: "1" })).calls.length, 0);
  assert.equal((await submit({ budget_id: ID, limit: "1" }, 200, "https://evil.example")).calls.length, 0);
  assert.equal((await submit({ budget_id: ID, limit: "1" }, 403)).location, "/costs?error=forbidden");
});

test("NC-026-03 PATCH allowlist is separate from POST and exact", async () => {
  assert.ok(allowedPatch(`/org/budgets/${ID}`));
  for (const bad of [`/org/budgets/${ID}/clear-overrun`, "/org/budgets", `/org/agents/${ID}`, `/org/budgets/${ID}?x=1`]) assert.ok(!allowedPatch(bad), bad);
  assert.ok(!allowedPost(`/org/budgets/${ID}`));
  await assert.rejects(apiPatch(`/org/budgets/${ID}/clear-overrun`, TOKEN, {}), /path not allowed/);
  assert.deepEqual(await apiPatch(`/org/budgets/${ID}`, "bad token", {}, {}, async () => { throw new Error("no call"); }), { status: 401, body: null });
});

test("month range for the cost report", () => {
  assert.deepEqual(monthRange("2026-02"), { month: "2026-02", from: "2026-02-01", to: "2026-02-28" });
  assert.equal(monthRange("2028-02").to, "2028-02-29");
  assert.equal(monthRange("2026-12").to, "2026-12-31");
  for (const bad of ["2026-13", "2026-1", "1999-12", "2026-12-01", "", undefined, ["2026-12"], "2026-12&group_by=task"]) assert.equal(monthRange(bad), null, String(bad));
});

test("costs page: admin/owner only, edit form only for owner", () => {
  const page = readFileSync("app/costs/page.js", "utf8");
  assert.match(page, /if \(role !== "admin" && role !== "owner"\) \{/);
  assert.match(page, /\{owner \? \(\s*<td>\s*<form method="post" action="\/actions\/budget-limit">/);
});

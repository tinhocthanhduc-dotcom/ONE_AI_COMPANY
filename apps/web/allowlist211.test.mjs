import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { test } from "node:test";
import { POST as cases } from "./app/actions/cases/route.js";
import { POST as my } from "./app/actions/my/route.js";
import { POST as requests } from "./app/actions/requests/route.js";
import { allowedPost } from "./app/lib/api.mjs";

const TOKEN = "abcdefghijklmnopqrstuvwxyz0123456789_-AB";
const ID = "0f94c31d-d6d3-4df8-beed-24270aff119d";

async function submit(route, fields) {
  const form = new FormData();
  for (const [k, v] of Object.entries(fields)) form.set(k, v);
  const calls = [];
  const original = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    calls.push(`${init.method} ${String(url).replace(/^https?:\/\/[^/]+/, "")}`);
    return { ok: true, status: 200, json: async () => ({}) };
  };
  try {
    const r = await route({ headers: new Headers({ origin: "http://localhost:3000", host: "localhost:3000" }),
      cookies: { get: () => ({ value: TOKEN }) }, formData: async () => form });
    return { location: r.headers.get("location"), calls };
  } finally {
    globalThis.fetch = original;
  }
}

test("NC-211-01 app approval, to-quote and the owner's requests reach the API", async () => {
  const item = { item_department_0: "sales", item_title_0: "Gọi khách" };
  const rows = [
    [cases, { op: "app_approve", case_id: ID }, `/org/cases/${ID}/app-decision`, "app_decided"],
    [cases, { op: "to_quote", case_id: ID }, `/org/cases/${ID}/to-quote`, "case_to_quote"],
    [my, { action: "to_quote", case_id: ID }, `/org/my/cases/${ID}/to-quote`, "my_to_quote"],
    [requests, { op: "create", title: "Tăng đơn", due_on: "2026-12-31", ...item }, "/org/requests", "request_created"],
    [requests, { op: "plan", request_id: ID }, `/org/requests/${ID}/plan`, "request_plan"],
    [requests, { op: "add", request_id: ID, ...item }, `/org/requests/${ID}/items`, "request_items"],
    [requests, { op: "decide", request_id: ID, verdict: "accept" }, `/org/requests/${ID}/decide`, "request_accept"],
  ];
  for (const [route, fields, path, ok] of rows) {
    const r = await submit(route, fields);
    assert.deepEqual(r.calls, [`POST ${path}`]);
    assert.match(r.location, new RegExp(`[?&]ok=${ok}$`));
  }
});

// The form builders in app/lib/*.mjs write the POST paths; a path missing from the allowlist becomes HTTP 500.
// Every placeholder must be listed here with the values it can take, so a new one cannot slip through unread.
const VALUES = { id: [ID], item: [ID], m: ["2026-12"], action: ["accept", "start", "done", "decline"],
  op: ["send", "cancel"], kind: ["payments", "expenses", "capital"] };

function expand(path) {
  const hit = path.match(/\$\{([^}]+)\}/);
  if (!hit) return [path];
  assert.ok(Object.hasOwn(VALUES, hit[1]), `unknown placeholder in ${path}`);
  return VALUES[hit[1]].flatMap((v) => expand(path.replace(hit[0], v)));
}

test("NC-211-02 every API path built in app/lib is on the web allowlist", () => {
  let seen = 0;
  for (const file of readdirSync("app/lib").filter((f) => f.endsWith(".mjs") && f !== "api.mjs")) {
    const source = readFileSync(`app/lib/${file}`, "utf8");
    for (const [, , path] of source.matchAll(/(["`])(\/org\/.*?)\1/g)) {
      seen += 1;
      for (const p of expand(path)) assert.equal(allowedPost(p), true, `${file}: ${p}`);
    }
  }
  assert.ok(seen >= 70, `only ${seen} paths found`);
});

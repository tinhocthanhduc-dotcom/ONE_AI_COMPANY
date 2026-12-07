import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { POST } from "./app/actions/approval-decide/route.js";

const TOKEN = "abcdefghijklmnopqrstuvwxyz0123456789_-AB";
const ID = "0f94c31d-d6d3-4df8-beed-24270aff119d";

function request(fields) {
  const form = new FormData();
  for (const [k, v] of Object.entries(fields)) form.set(k, v);
  return { headers: new Headers({ origin: "http://localhost:3000", host: "localhost:3000" }), cookies: { get: () => ({ value: TOKEN }) }, formData: async () => form };
}

async function decide(actionType) {
  const calls = [];
  const original = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    calls.push([String(url).replace(/^https?:\/\/[^/]+/, ""), init?.method || "GET"]);
    if (!init?.method) return { ok: true, status: 200, json: async () => ({ id: ID, action_type: actionType }) };
    return { ok: true, status: 200, json: async () => ({ id: ID, status: "approved" }) };
  };
  try {
    const response = await POST(request({ approval_id: ID, decision: "approved", action_type: "ceo.subtask" }));
    return { location: response.headers.get("location"), calls };
  } finally {
    globalThis.fetch = original;
  }
}

test("NC-024-01 web decides only CEO subtasks; the type comes from the API, not the form", async () => {
  const ok = await decide("ceo.subtask");
  assert.equal(ok.location, "/approvals?ok=1");
  assert.deepEqual(ok.calls, [[`/org/approvals/${ID}`, "GET"], [`/org/approvals/${ID}/decide`, "POST"]]);
  for (const other of ["dev.dispatch", "email.send", "zalo.send", undefined]) {
    const r = await decide(other);
    assert.equal(r.location, "/approvals?error=forbidden", String(other));
    assert.deepEqual(r.calls, [[`/org/approvals/${ID}`, "GET"]], String(other)); // no decide call
  }
});

test("NC-024-02 approvals page shows no decide buttons for other types", () => {
  const page = readFileSync("app/approvals/page.js", "utf8");
  assert.match(page, /!WEB_DECIDABLE\.includes\(r\.action_type\) \? <p>Loại này chỉ xem/);
});

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { POST } from "./app/actions/agent-model/route.js";
import { allowedPost } from "./app/lib/api.mjs";
import { MODEL_KEYS } from "./app/lib/forms.mjs";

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

test("NC-025-11 web sends only catalog model keys to the agent model path", async () => {
  const ok = await submit({ agent_id: ID, model_key: "anthropic:claude-haiku-5-5" });
  assert.equal(ok.location, "/agents?ok=1");
  assert.deepEqual(ok.calls, [[`/org/agents/${ID}/model`, "POST", JSON.stringify({ model_key: "anthropic:claude-haiku-5-5" })]]);
  for (const bad of ["anthropic:claude-opus-5-5", "", "FAKE"]) {
    const r = await submit({ agent_id: ID, model_key: bad });
    assert.equal(r.location, "/agents?error=input", bad);
    assert.equal(r.calls.length, 0, bad);
  }
  assert.equal((await submit({ agent_id: "../budgets", model_key: "fake" })).calls.length, 0);
  assert.equal((await submit({ agent_id: ID, model_key: "fake" }, 200, "https://evil.example")).calls.length, 0);
});

test("NC-025-12 a non-owner refused by the API is shown as forbidden", async () => {
  const r = await submit({ agent_id: ID, model_key: "fake" }, 403);
  assert.equal(r.location, "/agents?error=forbidden");
});

test("model path is allowed only in its exact shape; keys match the API catalog", () => {
  assert.ok(allowedPost(`/org/agents/${ID}/model`));
  assert.ok(!allowedPost(`/org/agents/${ID}/model/x`));
  assert.ok(!allowedPost(`/org/agents/x/model`));
  const catalog = readFileSync("../api/model_catalog.py", "utf8");
  for (const key of MODEL_KEYS.filter((k) => k !== "fake")) assert.ok(catalog.includes(`ModelSpec("${key}"`), key);
  const page = readFileSync("app/agents/page.js", "utf8");
  assert.match(page, /\{owner && models\.length \? \(/);
});

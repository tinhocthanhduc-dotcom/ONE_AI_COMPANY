import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { allowedPost, apiPost } from "./app/lib/api.mjs";
import { errorCode, formAction } from "./app/lib/action.mjs";
import { isoDate, positiveInt, taskInput, vnMonthStart, vnToday } from "./app/lib/forms.mjs";

const TOKEN = "abcdefghijklmnopqrstuvwxyz0123456789_-AB";
const ID = "0f94c31d-d6d3-4df8-beed-24270aff119d";
const form = (entries) => { const f = new FormData(); for (const [k, v] of Object.entries(entries)) f.set(k, v); return f; };

test("NC-023-06 POST calls only to allowlisted API paths, with bearer token and idempotency key", async () => {
  for (const ok of ["/org/agents", `/org/agents/${ID}/status`, "/org/tasks", `/org/tasks/${ID}/transition`, `/org/approvals/${ID}/decide`, "/org/budgets", "/org/policy-versions"]) {
    assert.equal(allowedPost(ok), true, ok);
  }
  for (const bad of ["/org/memberships/x", `/org/tasks/${ID}/claim`, "/org/budgets/x/clear-overrun", "/auth/switch-org", "/org/agents?x=1",
    `/org/agents/${ID}/../status`, "//evil.invalid/org/agents", "/org/approvals", `/org/approvals/${ID.toUpperCase()}/decide`]) {
    assert.equal(allowedPost(bad), false, bad);
    await assert.rejects(apiPost(bad, TOKEN, {}), /path not allowed/);
  }
  const calls = [];
  const fetcher = async (url, init) => { calls.push([url, init]); return { ok: true, status: 201, json: async () => ({ id: ID }) }; };
  const r = await apiPost("/org/tasks", TOKEN, { title: "x" }, { idempotencyKey: "k-1", headers: { authorization: "Bearer evil", "x-one-client-ip": "203.0.113.5" } }, fetcher, "http://api");
  assert.deepEqual(r, { status: 201, body: { id: ID } });
  const init = calls[0][1];
  assert.equal(init.method, "POST");
  assert.equal(init.headers.authorization, `Bearer ${TOKEN}`); // caller headers cannot replace the token
  assert.equal(init.headers["idempotency-key"], "k-1");
  assert.equal(init.redirect, "error");
  assert.deepEqual(await apiPost("/org/tasks", "bad token", {}, {}, fetcher, "http://api"), { status: 401, body: null });
  assert.equal(calls.length, 1);
  assert.deepEqual(await apiPost("/org/tasks", TOKEN, {}, {}, async () => { throw new Error("down"); }, "http://api"), { status: 502, body: null });
});

test("NC-023-07 form input is validated before any API call", () => {
  assert.deepEqual(taskInput("research", form({ question: "  Thị trường máy in?  " })), { question: "Thị trường máy in?" });
  assert.equal(taskInput("research", form({ question: "   " })), null);
  assert.equal(taskInput("research", form({ question: "x".repeat(501) })), null);
  assert.deepEqual(taskInput("ceo", form({ goal: "Tăng doanh thu" })), { goal: "Tăng doanh thu" });
  assert.equal(taskInput("ceo", form({ question: "x" })), null);
  assert.deepEqual(taskInput("finance", form({ from: "2026-12-01", to: "2026-12-07" })), { from: "2026-12-01", to: "2026-12-07" });
  assert.deepEqual(taskInput("auditor", form({ from: "2026-12-01", to: "2026-12-07", question: " q " })), { from: "2026-12-01", to: "2026-12-07", question: "q" });
  assert.equal(taskInput("finance", form({ from: "2026-12-08", to: "2026-12-07" })), null);
  assert.equal(taskInput("finance", form({ from: "2026-02-30", to: "2026-03-01" })), null);
  assert.equal(taskInput("dev", form({ question: "x" })), null);
  assert.equal(isoDate("2026-1-1"), null);
  assert.equal(positiveInt(form({ n: "100000" }), "n", 1_000_000_000), 100000);
  for (const bad of ["0", "-5", "1e6", "1.5", "", " ", "99999999999999999", "2000000000"]) assert.equal(positiveInt(form({ n: bad }), "n", 1_000_000_000), null, bad);
  assert.equal(vnMonthStart(new Date("2026-11-30T17:30:00Z")), "2026-12-01"); // 00:30 on 1 Dec in Vietnam
  assert.equal(vnMonthStart(new Date("2026-11-30T16:59:00Z")), "2026-11-01");
  assert.equal(vnToday(new Date("2026-12-07T17:01:00Z")), "2026-12-08");
});

test("NC-023-08 every action route is a formAction (Origin + session checks), relative redirects only", () => {
  const dirs = readdirSync("app/actions");
  assert.deepEqual(dirs.sort(), ["action-plan-decide", "ads", "agent-create", "agent-model", "agent-status", "ai-staff", "app-briefs", "approval-decide", "apps", "ask", "budget-create", "budget-limit", "bulk-prepare", "cases", "channel-brevo", "channel-brevo-delete", "channel-facebook", "channel-facebook-delete", "channel-web-form", "channel-web-form-delete", "channel-wordpress", "channel-wordpress-delete", "consents", "content-plan-create", "content-plan-item", "content-plan-pace", "content-plan-videos", "contracts", "effect", "einvoice", "facebook-prepare", "goals", "inquiries", "ledger", "menu", "messenger-prepare", "morning", "my", "new-customers", "one-leads", "order-recipient-erase", "outbound-prepare", "outbound-reconcile", "outbound-withdraw", "password-change", "policy-create", "profile-save", "prospects", "requests", "reviews", "schedule-create", "schedule-status", "send-switch", "source-app-key", "source-create", "source-delete", "source-marketplace", "source-sync", "source-upload", "staff", "start", "start-file", "stock", "stock-item", "support", "task-create", "task-transition", "wordpress-prepare"]);
  for (const dir of dirs) {
    const source = readFileSync(`app/actions/${dir}/route.js`, "utf8");
    // ONE-228: the question box gets JSON back; askAction makes the same checks (ask228.test.mjs NC-228-21).
    assert.match(source, dir === "ask" ? /return askAction\(request\);/ : /export const POST = formAction\(/, dir);
    assert.equal(/export (async )?function (GET|PUT|PATCH|DELETE)|request\.url|NextResponse\.redirect|fetch\(/.test(source), false, dir);
  }
});

test("NC-023-09 formAction: cross-origin 403, no session → /login, handler result → relative 303", async () => {
  let called = 0;
  const POST = formAction(async () => { called += 1; return { back: "/agents", error: "forbidden" }; });
  const req = (headers, cookie) => ({ headers: new Headers(headers), cookies: { get: () => (cookie ? { value: cookie } : undefined) }, formData: async () => new FormData() });
  assert.equal((await POST(req({ origin: "https://evil.invalid", host: "localhost:3000" }, TOKEN))).status, 403);
  assert.equal((await POST(req({ host: "localhost:3000" }, TOKEN))).status, 403);
  const noSession = await POST(req({ origin: "http://localhost:3000", host: "localhost:3000" }, undefined));
  assert.equal(noSession.status, 303);
  assert.equal(noSession.headers.get("location"), "/login");
  assert.equal(called, 0);
  const done = await POST(req({ origin: "http://localhost:3000", host: "localhost:3000" }, TOKEN));
  assert.equal(done.headers.get("location"), "/agents?error=forbidden");
  const expired = await formAction(async () => ({ back: "/agents", status: 401, error: "session" }))(req({ origin: "http://localhost:3000", host: "localhost:3000" }, TOKEN));
  assert.equal(expired.headers.get("location"), "/login");
  assert.deepEqual([401, 403, 404, 409, 422, 500, 502].map(errorCode), ["session", "forbidden", "notfound", "conflict", "input", "api", "api"]);
});

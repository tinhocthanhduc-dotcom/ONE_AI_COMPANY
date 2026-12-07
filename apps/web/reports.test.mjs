import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join } from "node:path";
import { apiGet, isUuid, sessionFromSetCookie, validToken } from "./app/lib/api.mjs";
import { clientIp, forwardIpHeader } from "./app/lib/clientip.mjs";
import { sameOrigin } from "./app/lib/origin.mjs";
import { formatVnd, reportView, safeHttpUrl } from "./app/lib/report.mjs";
import { securityHeaders } from "./next.config.mjs";

const XSS = '<img src=x onerror="alert(1)"><script>alert(2)</script>';
const TOKEN = "abcdefghijklmnopqrstuvwxyz0123456789_-AB";

function strings(value, out = []) {
  if (typeof value === "string") out.push(value);
  else if (Array.isArray(value)) value.forEach((v) => strings(v, out));
  else if (value && typeof value === "object") Object.values(value).forEach((v) => strings(v, out));
  return out;
}

test("NC-020-01 report HTML stays plain text in the view model", () => {
  const view = reportView({ id: "r1", kind: "research", actual_minor: 40, report: {
    question: XSS, summary: XSS, findings: [{ claim: XSS, source_ids: [1] }],
    sources: [{ id: 1, title: XSS, url: "https://example.invalid/a" }], confidence: "low", open_questions: [XSS] } });
  assert.equal(view.title, XSS); // React renders this as text, never as markup
  for (const value of strings(view)) assert.equal(typeof value, "string");
  assert.equal(view.sources[0].href, "https://example.invalid/a");
});

test("NC-020-02 only plain http(s) links become clickable", () => {
  for (const bad of ["javascript:alert(1)", "JAVASCRIPT:alert(1)", " javascript:alert(1)", "data:text/html,<script>alert(1)</script>",
    "vbscript:x", "//evil.invalid/x", "/relative", "https://user:pw@evil.invalid", "http://a b.invalid", "file:///etc/passwd", 42, null]) {
    assert.equal(safeHttpUrl(bad), null, String(bad));
  }
  assert.equal(safeHttpUrl("http://example.invalid/x?y=1"), "http://example.invalid/x?y=1");
  const view = reportView({ kind: "research", report: { sources: [{ id: 1, title: "t", url: "javascript:alert(1)" }] } });
  assert.equal(view.sources[0].href, null);
});

test("NC-020-03 every report kind and malformed rows render as text only", () => {
  const rows = [
    { kind: "ceo_plan", report: { goal: XSS, rationale: XSS, subtasks: [{ title: XSS, role_key: "research", brief: XSS, priority: 5 }] } },
    { kind: "finance", actual_minor: null, report: { period: { from: "2026-12-01", to: "2026-12-07" }, summary: XSS,
      observations: [{ metric: "total.actual_minor", value: 300, comment: XSS }], risks: [XSS], recommendations: [XSS], confidence: "low" } },
    { kind: "audit", report: { period: {}, summary: XSS, flags: { [XSS]: {} }, findings: [{ severity: "high", title: XSS, detail: XSS, evidence: [{ metric: "m", value: 1 }] }], recommendations: [XSS], overall: "attention" } },
    { kind: "unknown", report: { anything: XSS } },
    { kind: "research", report: ["not", "an", "object"] },
    { kind: "finance", report: { observations: "not a list", period: null } },
    null,
  ];
  for (const row of rows) {
    const view = reportView(row);
    for (const value of strings(view)) assert.equal(typeof value, "string");
  }
  assert.equal(reportView(rows[1]).cost, "ẩn");
  assert.equal(formatVnd(300).includes("300"), true);
});

test("NC-020-04 no component renders raw HTML", () => {
  const files = [];
  const walk = (dir) => readdirSync(dir).forEach((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) walk(path); else if (/\.(m?js|jsx)$/.test(name)) files.push(path);
  });
  walk("app");
  for (const file of files) {
    const source = readFileSync(file, "utf8");
    assert.equal(/dangerouslySetInnerHTML|innerHTML|eval\(|new Function/.test(source), false, file);
  }
});

test("NC-020-05 login/logout require a same-origin Origin header", () => {
  const req = (headers) => ({ headers: new Headers(headers) });
  assert.equal(sameOrigin(req({ origin: "http://localhost:3000", host: "localhost:3000" })), true);
  assert.equal(sameOrigin(req({ origin: "https://evil.invalid", host: "localhost:3000" })), false);
  assert.equal(sameOrigin(req({ host: "localhost:3000" })), false);
  assert.equal(sameOrigin(req({ origin: "null", host: "localhost:3000" })), false);
  assert.equal(sameOrigin(req({ origin: "http://localhost:3000", host: "localhost:3000", "x-forwarded-host": "evil.invalid" })), true);
});

test("NC-020-06 API calls: allowlisted paths, bearer token, no token → 401 without a request", async () => {
  const calls = [];
  const fetcher = async (url, init) => { calls.push([url, init]); return { ok: true, status: 200, json: async () => [] }; };
  assert.deepEqual(await apiGet("/org/tasks?limit=100", TOKEN, fetcher, "http://api"), { status: 200, body: [] });
  assert.equal(calls[0][0], "http://api/org/tasks?limit=100");
  assert.equal(calls[0][1].headers.authorization, `Bearer ${TOKEN}`);
  assert.equal(calls[0][1].redirect, "error");
  assert.deepEqual(await apiGet("/org/tasks", undefined, fetcher, "http://api"), { status: 401, body: null });
  assert.deepEqual(await apiGet("/org/tasks", "bad token;", fetcher, "http://api"), { status: 401, body: null });
  assert.equal(calls.length, 1);
  for (const bad of ["http://evil.invalid/org", "//evil.invalid", "/auth/login", "/org/../admin", "/org/tasks#x"]) {
    await assert.rejects(apiGet(bad, TOKEN, fetcher, "http://api"), /path not allowed/, bad);
  }
  assert.deepEqual(await apiGet("/org/tasks", TOKEN, async () => { throw new Error("down"); }, "http://api"), { status: 502, body: null });
});

test("NC-020-07 task ids and session tokens are validated", () => {
  assert.equal(isUuid("0f94c31d-d6d3-4df8-beed-24270aff119d"), true);
  for (const bad of ["../reports", "0f94c31d-d6d3-4df8-beed-24270aff119d/../x", "", null]) assert.equal(isUuid(bad), false);
  assert.equal(validToken(TOKEN), true);
  assert.equal(validToken("short"), false);
  assert.equal(sessionFromSetCookie([`one_session=${TOKEN}; HttpOnly; Secure; SameSite=lax`]), TOKEN);
  assert.equal(sessionFromSetCookie(["other=1", "one_session=bad;value; HttpOnly"]), null);
  assert.equal(sessionFromSetCookie([]), null);
});

test("NC-020-08 security headers are set", () => {
  const headers = Object.fromEntries(securityHeaders.map((h) => [h.key, h.value]));
  assert.match(headers["Content-Security-Policy"], /frame-ancestors 'none'/);
  assert.match(headers["Content-Security-Policy"], /object-src 'none'/);
  assert.match(headers["Content-Security-Policy"], /form-action 'self'/);
  assert.equal(headers["X-Frame-Options"], "DENY");
  assert.equal(headers["X-Content-Type-Options"], "nosniff");
  assert.equal(headers["Referrer-Policy"], "same-origin"); // keeps Origin on same-origin posts
});

test("NC-020-09 client address comes from the socket unless the peer is a trusted proxy", () => {
  assert.equal(clientIp("203.0.113.5", "6.6.6.6", ""), "203.0.113.5"); // spoofed X-Forwarded-For ignored
  assert.equal(clientIp("::ffff:203.0.113.5", undefined, ""), "203.0.113.5");
  assert.equal(clientIp("10.0.0.2", "6.6.6.6, 203.0.113.9", "10.0.0.2"), "203.0.113.9"); // last hop from the proxy
  assert.equal(clientIp("10.0.0.2", "garbage", "10.0.0.2"), "10.0.0.2");
  assert.equal(clientIp("10.0.0.3", "203.0.113.9", "10.0.0.2"), "10.0.0.3");
  assert.equal(clientIp("not-an-ip", "203.0.113.9", "not-an-ip"), null);
  assert.deepEqual(forwardIpHeader(new Headers({ "x-one-client-ip": "203.0.113.5" })), { "x-one-client-ip": "203.0.113.5" });
  assert.deepEqual(forwardIpHeader(new Headers({ "x-one-client-ip": "1.2.3.4, 5.6.7.8" })), {});
  assert.deepEqual(forwardIpHeader(new Headers()), {});
});

test("NC-020-10 login/logout redirect with relative locations", () => {
  for (const file of ["app/auth/login/route.js", "app/auth/logout/route.js"]) {
    const source = readFileSync(file, "utf8");
    assert.equal(/request\.url|NextResponse\.redirect/.test(source), false, file);
  }
});

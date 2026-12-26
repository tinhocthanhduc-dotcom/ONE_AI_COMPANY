import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { allowedPost } from "./app/lib/api.mjs";
import { OFF_BY_DEFAULT, SCOPES } from "./app/lib/apps.mjs";
import { askAction } from "./app/lib/ask.mjs";
import { answerView, errorText } from "./app/lib/askview.mjs";

const request = (body, { origin = "https://one.example", token = "a".repeat(43) } = {}) => ({
  headers: new Headers({ origin, host: "one.example" }),
  cookies: { get: () => (token ? { value: token } : undefined) },
  json: async () => JSON.parse(body),
});

test("NC-228-20 the question goes to one path, trimmed; the answer comes back as it is", async () => {
  const calls = [];
  const post = async (...args) => { calls.push(args.slice(0, 3)); return { status: 200, body: { understood: true } }; };
  const r = await askAction(request('{"question":"  ai nợ nhiều nhất "}'), post);
  assert.deepEqual([r.status, await r.json()], [200, { understood: true }]);
  assert.deepEqual(calls, [["/org/ask", "a".repeat(43), { question: "ai nợ nhiều nhất" }]]);
  assert.equal(allowedPost("/org/ask"), true);
});

test("NC-228-21 another site, no session and bad input never reach the API", async () => {
  const post = async () => assert.fail("called");
  const status = async (...args) => (await askAction(request(...args), post)).status;
  assert.equal(await status('{"question":"a"}', { origin: "https://evil.example" }), 403);
  assert.equal(await status('{"question":"a"}', { token: null }), 401);
  for (const body of ["{", "null", "{}", '{"question":" "}', '{"question":5}', JSON.stringify({ question: "x".repeat(201) })]) {
    assert.equal(await status(body), 422);
  }
});

test("NC-228-22 the view keeps only text and internal links", () => {
  const v = answerView({ understood: true, title: "Doanh thu", period: "hôm nay (26/12)", lines: ["a", 5], rows: [{ name: "x", value: "1 đ" }, null],
    more: 3, href: "https://evil.example", as_of: "2026-12-26T14:05:00+07:00", stale: false, note: null });
  assert.deepEqual([v.title, v.lines, v.rows, v.more, v.href], ["Doanh thu, hôm nay (26/12)", ["a"], [{ name: "x", value: "1 đ" }], 3, null]);
  assert.match(v.source, /14:05/);
  assert.equal(answerView({ understood: true, href: "/restock" }).href, "/restock");
  assert.deepEqual(answerView({ understood: false, suggestions: ["Doanh thu", 1] }), { understood: false, suggestions: ["Doanh thu"] });
  assert.equal(answerView(null), null);
  assert.match(errorText(401), /Đăng nhập lại/);
});

test("NC-228-23 the browser part imports nothing from the server; the app scope is off until the owner ticks it", () => {
  assert.deepEqual(readFileSync("app/lib/askview.mjs", "utf8").match(/^import .*$/gm), ['import { vnDateTime } from "./datetime.mjs";']);
  assert.ok(SCOPES["answers.read"]);
  assert.ok(OFF_BY_DEFAULT.includes("answers.read"));
});

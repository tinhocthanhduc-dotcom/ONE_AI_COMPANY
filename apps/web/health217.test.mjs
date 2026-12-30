import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { healthAlert, healthView } from "./app/lib/health.mjs";
import { navGroups } from "./app/lib/nav.mjs";

test("NC-217-10 alert only when something is broken; at most three lines and how many more", () => {
  for (const none of [undefined, null, {}, { total: 0, lines: [] }, { total: 2, lines: "x" }, { total: 1, lines: [3, " "] }]) assert.equal(healthAlert(none), null);
  assert.deepEqual(healthAlert({ total: 5, lines: ["a", "b", "c", "d"] }), { lines: ["a", "b", "c"], more: 2 });
  assert.deepEqual(healthAlert({ total: "x", lines: ["a"] }), { lines: ["a"], more: 0 });
});

test("NC-217-11 page view: known source states, plain text, null when the API failed", () => {
  for (const status of [403, 502]) assert.equal(healthView({ status, body: null }), null);
  const v = healthView({ status: 200, body: { ok: false, checked_at: "2026-12-25T17:00:00+00:00", problems: [{ key: "k", text: "Khóa bị từ chối" }, null],
    worker: { alive: true, last_beat_at: "2026-12-25T16:59:00+00:00" }, steps: [{ step: "schedule pass failed", last_failed_at: "2026-12-25T16:50:00+00:00", failures: 7 }],
    sources: [{ name: "Đơn hàng", state: "key_rejected", last_synced_at: null }, { name: "lạ", state: "constructor" }],
    apps: [{ name: "App Marketing", silent: true, last_used_at: null }] } });
  assert.deepEqual(v.problems, ["Khóa bị từ chối"]);
  assert.equal(v.ok, false);
  assert.equal(v.workerAlive, true);
  assert.deepEqual([v.steps[0].step, v.steps[0].failures], ["schedule pass failed", 7]);
  assert.deepEqual(v.sources, [{ name: "Đơn hàng", state: "Bị từ chối khóa", synced: "chưa lần nào" }]);
  assert.deepEqual(v.apps, [{ name: "App Marketing", silent: true, used: "chưa lần nào" }]);
});

test("NC-217-12 health page for admin/owner in every sales model; alert on the home page and the brief", () => {
  const has = (role, model) => navGroups(role, false, model).some((g) => g.items.some((i) => i.href === "/health"));
  assert.ok(has("owner", "") && has("admin", "") && has("owner", "marketplace"));
  assert.ok(!has("operator", "") && !has("viewer", ""));
  assert.match(readFileSync("app/page.js", "utf8"), /healthAlert\(cc\?\.health\)/);
  assert.match(readFileSync("app/brief/page.js", "utf8"), /healthAlert\(b\.health\)/);
});

test("NC-244-W1 a failing step shows its cause for the technician, and nothing that is not a cause", () => {
  const steps = (cause) => healthView({ status: 200, body: { steps: [{ step: "zns follow-up failed", failures: 1, cause }] } }).steps[0].cause;
  assert.equal(steps("TypeError review_asks.py:151 expire_followups"), "TypeError review_asks.py:151 expire_followups");
  assert.deepEqual([steps(null), steps(undefined), steps(7), steps("Khách Nguyễn Văn A 0900000001"), steps("x".repeat(121)), steps("a\nb")], ["", "", "", "", "", ""]);
});

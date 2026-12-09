import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

test("NC-080-01 /tasks: give-task links only for operator and up", () => {
  const page = readFileSync("app/tasks/page.js", "utf8");
  assert.match(page, /const canGive = role === "operator" \|\| role === "admin" \|\| role === "owner";/);
  // Every link to /tasks/new sits behind canGive.
  const links = [...page.matchAll(/<Link href="\/tasks\/new"/g)].map((m) => m.index);
  assert.ok(links.length >= 1);
  for (const i of links) assert.match(page.slice(Math.max(0, i - 40), i), /canGive \? (<>\s*)?$/);
});

test("NC-080-02 /schedules: data and the add form load only for admin/owner", () => {
  const page = readFileSync("app/schedules/page.js", "utf8");
  assert.match(page, /const admin = role === "admin" \|\| role === "owner";/);
  assert.match(page, /const schedules = admin \? await load\("\/org\/schedules"\) : \{ status: 403, body: null \};/);
  assert.match(page, /const agents = admin \? await load\("\/org\/agents"\) : \{ status: 403, body: null \};/);
  assert.match(page, /\{!admin \? <p role="alert">Chỉ admin và chủ xem được lịch chạy\.<\/p> : null\}/);
  // Every form on the page is inside an admin-only block.
  const firstForm = page.indexOf("<form");
  const gate = page.indexOf("{admin ? (");
  assert.ok(gate > 0 && (firstForm === -1 || firstForm > gate), "forms after the admin gate");
});

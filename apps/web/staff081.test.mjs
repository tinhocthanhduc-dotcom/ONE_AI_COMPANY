import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { allowedPost } from "./app/lib/api.mjs";
import { OPS } from "./app/lib/cases.mjs";
import { amount } from "./app/lib/goals.mjs";
import { navGroups } from "./app/lib/nav.mjs";
import { myAction, profile, skills } from "./app/lib/staff.mjs";

const ID = "11111111-2222-4333-8444-555555555555";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  return data;
}

test("NC-081-W1 my case actions", () => {
  assert.deepEqual(myAction(form({ case_id: ID, action: "accept" })), [`/org/my/cases/${ID}/accept`, { note: "" }, "my_accept"]);
  assert.deepEqual(myAction(form({ case_id: ID, action: "done", note: " giao xong ", amount_minor: "450.000" })),
    [`/org/my/cases/${ID}/done`, { note: "giao xong", amount_minor: 450_000 }, "my_done"]);
  assert.deepEqual(myAction(form({ case_id: ID, action: "done", amount_minor: "" }))[1], { note: "" });
  assert.equal(myAction(form({ case_id: ID, action: "done", amount_minor: "1.5" })), null);
  assert.equal(myAction(form({ case_id: ID, action: "decline", note: " " })), null);
  assert.deepEqual(myAction(form({ case_id: ID, action: "decline", note: "Không có xe" }))[1], { note: "Không có xe" });
  assert.equal(myAction(form({ case_id: ID, action: "approve" })), null);
  assert.equal(myAction(form({ case_id: "../x", action: "accept" })), null);
  for (const a of ["accept", "start", "done", "decline"]) assert.ok(allowedPost(`/org/my/cases/${ID}/${a}`));
  assert.ok(!allowedPost(`/org/my/cases/${ID}/approve`));
});

test("NC-081-W2 staff profile form and auto-assign", () => {
  assert.deepEqual(profile(form({ user_id: ID, department: "service", skills: " Sửa máy in, Giao hàng ,", capacity: "5" })),
    [`/org/staff/${ID}`, { department: "service", skills: ["Sửa máy in", "Giao hàng"], capacity: 5 }, "staff_saved"]);
  for (const bad of [{ capacity: "0" }, { capacity: "101" }, { department: "Kho!" }, { skills: "x".repeat(41) }, { user_id: "x" }]) {
    assert.equal(profile(form({ user_id: ID, department: "sales", skills: "", capacity: "3", ...bad })), null, JSON.stringify(bad));
  }
  assert.equal(skills(Array(11).fill("a").join(",")), null);
  assert.ok(allowedPost(`/org/staff/${ID}`) && !allowedPost("/org/staff/x"));
  const [, body] = OPS.create(form({ title: "Giao mực", department: "operations", assignee: "auto" }));
  assert.deepEqual(body, { process: "manual", title: "Giao mực", department: "operations", note: "", auto_assign: true });
});

test("NC-081-W3 menu, owner-only KPI, amount separators (review #184 I3)", () => {
  const hrefs = (role) => navGroups(role).flatMap((g) => g.items.map((i) => i.href));
  assert.ok(hrefs("operator").includes("/my") && !hrefs("viewer").includes("/my"));
  assert.ok(hrefs("admin").includes("/staff") && !hrefs("operator").includes("/staff"));
  const page = readFileSync(new URL("./app/staff/page.js", import.meta.url), "utf8");
  assert.match(page, /const kpi = owner \? await load/);
  assert.equal(amount("1.5"), null);
  assert.equal(amount("1,50"), null);
  assert.equal(amount("9.000.000"), 9_000_000);
  assert.equal(amount("12"), 12);
});

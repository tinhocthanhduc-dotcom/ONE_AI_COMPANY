import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { allowedPost } from "./app/lib/api.mjs";
import { OPS, amount, backTo, figure, month, shiftMonth } from "./app/lib/goals.mjs";
import { navGroups } from "./app/lib/nav.mjs";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  return data;
}

test("NC-079-W1 goal and target forms", () => {
  assert.deepEqual(OPS.goal(form({ key: "revenue", target_minor: "500.000.000", note: " tết " }), "2026-12"),
    ["/org/goals/2026-12/goal", { key: "revenue", target_minor: 500_000_000, note: "tết" }, "goal_set"]);
  for (const bad of [{ key: "profit" }, { target_minor: "-1" }, { target_minor: "1,5tr" }, { target_minor: "1.5e9" }, { note: "x".repeat(301) }]) {
    assert.equal(OPS.goal(form({ key: "revenue", target_minor: "1", ...bad }), "2026-12"), null, JSON.stringify(bad));
  }
  assert.deepEqual(OPS.target(form({ key: "sales.orders", target: "40" }), "2026-12"),
    ["/org/goals/2026-12/target", { key: "sales.orders", target: 40 }, "kpi_target_set"]);
  assert.equal(OPS.target(form({ key: "../x", target: "1" }), "2026-12"), null);
  assert.deepEqual(OPS.split(form({}), "2026-12"), ["/org/goals/2026-12/split", {}, "kpi_split"]);
  assert.equal(amount("9 000 000"), 9_000_000);
  assert.equal(amount("10000000000000000"), null);
});

test("NC-079-W2 months, links and allowlist", () => {
  assert.equal(month("2026-12"), "2026-12");
  for (const bad of ["2026-13", "2026-1", "../x", "1999-12", null]) assert.equal(month(bad), null);
  assert.equal(shiftMonth("2026-12", 1), "2027-01");
  assert.equal(shiftMonth("2026-01", -1), "2025-12");
  assert.equal(backTo(form({ month: "2026-12" })), "/goals?month=2026-12");
  assert.equal(backTo(form({ month: "x" })), "/goals");
  for (const op of ["goal", "target", "split"]) assert.ok(allowedPost(`/org/goals/2026-12/${op}`));
  assert.ok(!allowedPost("/org/goals/2026-12/delete") && !allowedPost("/org/goals/x/split"));
  assert.equal(figure("vnd", 1500000), `${(1500000).toLocaleString("vi-VN")} đ`);
  assert.equal(figure("count", null), "—");
});

test("NC-079-W3 menu: admin/owner only; page shows owner forms only to the owner", () => {
  const hrefs = (role) => navGroups(role).flatMap((g) => g.items.map((i) => i.href));
  assert.ok(hrefs("admin").includes("/goals") && hrefs("owner").includes("/goals"));
  assert.ok(!hrefs("operator").includes("/goals") && !hrefs("viewer").includes("/goals"));
  const page = readFileSync(new URL("./app/goals/page.js", import.meta.url), "utf8");
  assert.match(page, /const writable = owner && body\.period !== "past"/);
  assert.doesNotMatch(page, /dangerouslySetInnerHTML/);
});

import { test } from "node:test";
import assert from "node:assert/strict";
import { allowedPost } from "./app/lib/api.mjs";
import { navGroups } from "./app/lib/nav.mjs";
import { backTo, monthRef, pctBody, percent } from "./app/lib/effect.mjs";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.append(k, v);
  return data;
}

test("NC-155-W1 control share body: whole number 0–20", () => {
  assert.deepEqual(pctBody(form({ holdout_pct: "10" })), { holdout_pct: 10 });
  assert.deepEqual(pctBody(form({ holdout_pct: " 0 " })), { holdout_pct: 0 });
  for (const bad of ["21", "-1", "5.5", "", "abc", "100"]) assert.equal(pctBody(form({ holdout_pct: bad })), null, bad);
  assert.equal(pctBody(form({})), null);
});

test("NC-155-W2 route, back link, percent and menu", () => {
  assert.ok(allowedPost("/org/effect/settings"));
  assert.ok(!allowedPost("/org/effect"));
  assert.equal(backTo("2026-12"), "/effect?month=2026-12");
  assert.equal(backTo("https://evil.example"), "/effect");
  assert.equal(monthRef("2026-13"), null);
  assert.equal(percent(0.755), "76%");
  assert.equal(percent(null), "–");
  const items = (role) => navGroups(role).flatMap((g) => g.items);
  assert.ok(items("owner").some((i) => i.href === "/effect"));
  assert.ok(items("admin").some((i) => i.href === "/effect"));
  assert.ok(!items("operator").some((i) => i.href === "/effect"));
});

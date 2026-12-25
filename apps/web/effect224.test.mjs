import { test } from "node:test";
import assert from "node:assert/strict";
import { weekLines, weekRows } from "./app/lib/effect.mjs";

test("NC-224-W1 week rows keep «no figure» apart from 0", () => {
  const week = { from: "2026-12-14", to: "2026-12-20", old_extra_minor: null, new_orders_minor: 2000000, ai_cost_minor: 5000,
    net_minor: null, collected: { money_minor: 700000 }, owner_minutes: 14 };
  const [a, b] = weekRows({ weeks: [week, { ...week, old_extra_minor: 0, net_minor: -5000 }, { from: "x" }, null] });
  assert.deepEqual(a, { from: "2026-12-14", label: "14/12–20/12", old: null, fresh: 2000000, ai: 5000, net: null, collected: 700000, minutes: 14 });
  assert.equal(b.old, 0);
  assert.equal(b.net, -5000);
  for (const bad of [null, {}, { weeks: "x" }]) assert.deepEqual(weekRows(bad), []);
});

test("NC-224-W2 brief lines: only text, none in older briefs", () => {
  assert.deepEqual(weekLines({ lines: ["ONE tuần…", 5, " "] }), ["ONE tuần…"]);
  for (const bad of [undefined, null, {}, { lines: "x" }]) assert.deepEqual(weekLines(bad), []);
});

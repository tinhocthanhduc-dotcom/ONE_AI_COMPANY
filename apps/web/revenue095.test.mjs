import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { barWidth, monthLabel, months, movers, pct, signed, suggestions, vnd } from "./app/lib/revenue.mjs";

test("NC-095-01 revenue helpers: numbers, percent, bars, months", () => {
  assert.equal(vnd(4_400_000), "4.400.000 đ");
  assert.equal(vnd("1"), "0 đ");
  assert.equal(pct(12), "+12%");
  assert.equal(pct(-3), "-3%");
  assert.equal(pct(null), "—");
  assert.equal(signed(-2_000_000), "-2.000.000 đ");
  assert.equal(signed(0), "0 đ");
  assert.equal(monthLabel("2026-12"), "12/2026");
  assert.equal(monthLabel("2026-13"), "—");
  assert.equal(barWidth(50, 100), 50);
  assert.equal(barWidth(1, 10_000), 1);
  assert.equal(barWidth(5, 0), 0);
  assert.equal(months({ months: [{ month: "2026-11" }, { month: "../x" }, null] }).length, 1);
  assert.deepEqual(movers({ up: "x", down: [null, { label: "A" }] }), { up: [], down: [{ label: "A" }] });
  assert.deepEqual(suggestions({ suggestions: [{ key: "keep", target_minor: 1 }, { key: "evil", target_minor: 2 }, { key: "grow", target_minor: -1 }] }),
    [{ key: "keep", target_minor: 1 }]);
});

test("NC-095-02 page: admin/owner only, goal form only for the owner, posts to the goals action", () => {
  const page = readFileSync("app/revenue/page.js", "utf8");
  assert.match(page, /if \(role !== "admin" && role !== "owner"\) \{/);
  assert.ok(page.indexOf('if (role !== "admin"') < page.indexOf("load(`/org/revenue"));
  assert.match(page, /\{owner \? \(\s*<form method="post" action="\/actions\/goals"/);
  assert.match(page, /name="key" value="revenue"/);
  assert.doesNotMatch(page, /dangerouslySetInnerHTML/);
});

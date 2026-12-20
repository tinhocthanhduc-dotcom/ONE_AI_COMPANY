import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { hasAppPl, maybeVnd, plLines } from "./app/lib/revenue.mjs";

test("NC-205-01 app P&L lines: only figures the app sent, costs shown as reductions", () => {
  assert.deepEqual(plLines(null), []);
  assert.deepEqual(plLines("x"), []);
  const lines = plLines({ revenue_minor: 100, cost_minor: 60, gross_minor: 40, payroll_minor: null, expenses_minor: 5,
    other_minor: -2, before_owner_minor: 37, owner_salary_minor: 10, net_minor: -3, cash_net_minor: 9 });
  assert.deepEqual(lines.map((l) => [l.key, l.value, l.total]), [
    ["revenue_minor", 100, false], ["cost_minor", -60, false], ["gross_minor", 40, true], ["expenses_minor", -5, false],
    ["other_minor", 2, false], ["before_owner_minor", 37, true], ["owner_salary_minor", -10, false], ["net_minor", -3, true],
  ]);
  assert.equal(hasAppPl([{ app_gross_minor: null }, { app_net_minor: 0 }]), true);
  assert.equal(hasAppPl([{ app_gross_minor: null, app_net_minor: null }]), false);
  assert.equal(hasAppPl(null), false);
  assert.equal(maybeVnd(null), "—");
  assert.equal(maybeVnd(-1_000_000), "-1.000.000 đ");
});

test("NC-205-02 revenue page: app columns and block only when the app sent figures, source named", () => {
  const page = readFileSync("app/revenue/page.js", "utf8");
  assert.match(page, /\{appPl \? <><th scope="col">Lãi gộp \(app\)<\/th>/);
  assert.match(page, /\{lines\.length \? \(\s*<section className="panel rev-block" aria-label="Lãi lỗ tháng theo app quản lý">/);
  assert.match(page, /Nguồn: app quản lý/);
  assert.match(page, /ONE không tính lại/);
});

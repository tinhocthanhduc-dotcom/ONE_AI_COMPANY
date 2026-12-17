import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { allowedPost } from "./app/lib/api.mjs";
import { navGroups } from "./app/lib/nav.mjs";
import { number, parseLines, stockBatch } from "./app/lib/stock.mjs";

const form = (entries) => { const f = new FormData(); for (const [k, v] of Object.entries(entries)) f.set(k, v); return f; };
const hrefs = (groups) => groups.flatMap((g) => g.items.map((i) => i.href));

test("ONE-170 numbers pasted from Excel, VN and EN style", () => {
  assert.equal(number("1.234"), 1234);
  assert.equal(number("1.234,5"), 1234.5);
  assert.equal(number("1,234.5"), 1234.5);
  assert.equal(number("55.000 đ"), 55000);
  assert.equal(number("2,5"), 2.5);
  assert.equal(number("-3"), -3);
  assert.equal(number(""), null);
  assert.equal(number("abc"), undefined);
});

test("ONE-170 stock lines: header skipped, tabs or semicolons, rules per kind", () => {
  const raw = "SKU\tSố lượng\tGiá vốn\tTên\nAO-1\t40\t55.000\tÁo thun\nAO-2\t2,5";
  assert.deepEqual(parseLines(raw, "count"), [
    { sku: "AO-1", quantity: 40, unit_cost_minor: 55000, name: "Áo thun" }, { sku: "AO-2", quantity: 2.5 }]);
  assert.deepEqual(parseLines("AO-1;-2;Hỏng", "adjust"), [{ sku: "AO-1", quantity: -2, name: "Hỏng" }]);
  for (const [bad, kind] of [["AO-1\t-1", "count"], ["AO-1\t0", "receive"], ["AO-1\t0", "adjust"], ["AO-1\t1\nAO-1\t2", "count"],
    ["AO-1\t1\t12,5", "receive"], ["AO-1\tx", "count"], ["", "count"], ["\t5", "count"]]) {
    assert.equal(parseLines(bad, kind), null, `${kind}: ${bad}`);
  }
  assert.equal(parseLines(Array.from({ length: 501 }, (_, i) => `S${i}\t1`).join("\n"), "count"), null);
});

test("ONE-179 stock lines typed with spaces", () => {
  assert.deepEqual(parseLines("AO-DEN-M   40  55.000 Áo thun đen M\nAO-TRANG-L 25 55000\nAO-XANH 3 Áo xanh", "count"), [
    { sku: "AO-DEN-M", quantity: 40, unit_cost_minor: 55000, name: "Áo thun đen M" },
    { sku: "AO-TRANG-L", quantity: 25, unit_cost_minor: 55000 },
    { sku: "AO-XANH", quantity: 3, name: "Áo xanh" }]);
  assert.deepEqual(parseLines("AO-1 -2 Hỏng 2 cái", "adjust"), [{ sku: "AO-1", quantity: -2, name: "Hỏng 2 cái" }]);
  assert.deepEqual(parseLines("AO-1; 4; 10000; Áo", "receive"), [{ sku: "AO-1", quantity: 4, unit_cost_minor: 10000, name: "Áo" }]);
  assert.equal(parseLines("AO-1 x", "count"), null);
});

test("ONE-170 stock batch from the form", () => {
  assert.deepEqual(stockBatch(form({ kind: "receive", moved_on: "2026-12-17", note: " Lô 2 ", lines: "A\t3\t10000" })),
    { kind: "receive", moved_on: "2026-12-17", note: "Lô 2", lines: [{ sku: "A", quantity: 3, unit_cost_minor: 10000 }] });
  assert.equal(stockBatch(form({ kind: "lend", moved_on: "2026-12-17", lines: "A\t3" })), null);
  assert.equal(stockBatch(form({ kind: "count", moved_on: "17/12/2026", lines: "A\t3" })), null);
  assert.equal(stockBatch(form({ kind: "count", moved_on: "2026-12-17", note: "x".repeat(301), lines: "A\t3" })), null);
  assert.ok(allowedPost("/org/stock/moves"));
  assert.ok(!allowedPost("/org/stock/moves/x") && !allowedPost("/org/stock"));
});

test("ONE-170 Kho hàng is in the menu for marketplace shops only, admin+", () => {
  assert.ok(hrefs(navGroups("owner", false, "marketplace")).includes("/stock"));
  assert.ok(hrefs(navGroups("admin", false, "marketplace")).includes("/stock"));
  assert.ok(!hrefs(navGroups("owner", false, "")).includes("/stock"));
  assert.ok(!hrefs(navGroups("owner")).includes("/stock"));
  assert.ok(!hrefs(navGroups("viewer", false, "marketplace")).includes("/stock"));
  const page = readFileSync("app/stock/page.js", "utf8");
  assert.match(page, /role !== "admin" && role !== "owner"/);
  assert.match(page, /<Nav [^>]*sales=\{me\.body\?\.sales_model\} \/>/);
  assert.doesNotMatch(page, /dangerouslySetInnerHTML/);
});

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { FUNNELS, customerCode, days, lostRows, rate } from "./app/lib/salespages.mjs";

test("NC-116-01 order window and customer code are whitelisted and trimmed", () => {
  assert.equal(days("7"), 7);
  assert.equal(days("90"), 90);
  for (const bad of [undefined, "", "365", "-1", "7.5", "abc"]) assert.equal(days(bad), 30, String(bad));
  assert.equal(customerCode("  KH-01 "), "KH-01");
  assert.equal(customerCode("KH\u0000-\n01"), "KH-01");
  assert.equal(customerCode("x".repeat(150)).length, 100);
  assert.equal(customerCode(["KH"]), "");
});

test("NC-116-02 lost reasons and close rate are safe to show", () => {
  assert.deepEqual(lostRows({ price: 2, no_need: 0, weird: 1, bad: "3" }), [
    { key: "price", label: "Chê giá", n: 2 }, { key: "weird", label: "weird", n: 1 }]);
  assert.deepEqual(lostRows(null), []);
  assert.equal(rate(67), "67%");
  assert.equal(rate(null), "—");
  assert.deepEqual(Object.keys(FUNNELS), ["quote", "repurchase"]);
});

test("NC-116-03 pages read only: no forms posting, admin gate, API paths", () => {
  const funnel = readFileSync("app/lib/SalesFunnel.js", "utf8");
  const orders = readFileSync("app/orders/page.js", "utf8");
  for (const src of [funnel, orders]) {
    assert.doesNotMatch(src, /method="post"|dangerouslySetInnerHTML/);
    assert.match(src, /role !== "admin" && role !== "owner"/);
  }
  assert.match(funnel, /\/org\/sales-cases\?process=\$\{f\.process\}&month=\$\{m\}/);
  assert.match(orders, /\/org\/orders\?\$\{query\}/);
  const contracts = readFileSync("app/contracts/page.js", "utf8");
  assert.match(contracts, /Mỗi khoản tiền chỉ ghi một lần/); // review #218 Info
});

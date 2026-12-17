import assert from "node:assert/strict";
import { test } from "node:test";
import { allowedPost } from "./app/lib/api.mjs";
import { itemEdit } from "./app/lib/stock.mjs";

const form = (o) => { const f = new FormData(); for (const [k, v] of Object.entries(o)) f.set(k, v); return f; };
const orig = { orig_name: "Áo", orig_on_hand: "8", orig_unit_cost: "50000", orig_sale_price: "" };

test("ONE-180 item edit sends only what changed", () => {
  assert.deepEqual(itemEdit(form({ sku: "A1", name: "Áo", on_hand: "8", unit_cost: "50000", sale_price: "", ...orig })), { sku: "A1" });
  assert.deepEqual(itemEdit(form({ sku: "A1", name: "Áo  thun ", on_hand: "20", unit_cost: "50.000", sale_price: "65.000", ...orig })),
    { sku: "A1", name: "Áo thun", on_hand: 20, sale_price_minor: 65000 });
  assert.deepEqual(itemEdit(form({ sku: "A1", name: "Áo", on_hand: "8", unit_cost: "60000", sale_price: "", ...orig })),
    { sku: "A1", unit_cost_minor: 60000 });
  // Clearing a price that was set sends null.
  assert.deepEqual(itemEdit(form({ sku: "A1", name: "Áo", on_hand: "8", unit_cost: "50000", sale_price: "", ...orig, orig_sale_price: "70000" })),
    { sku: "A1", sale_price_minor: null });
});

test("ONE-180 new SKU and bad values", () => {
  assert.deepEqual(itemEdit(form({ new: "1", sku: " NEW 1 ", name: "Mới", on_hand: "5", unit_cost: "10000", sale_price: "" })),
    { sku: "NEW 1", name: "Mới", on_hand: 5, unit_cost_minor: 10000 });
  for (const bad of [{ sku: "", on_hand: "1" }, { sku: "A", on_hand: "-1" }, { sku: "A", on_hand: "x" },
    { sku: "A", unit_cost: "12,5" }, { sku: "A", sale_price: "-5" }, { sku: "x".repeat(101), on_hand: "1" }]) {
    assert.equal(itemEdit(form({ new: "1", ...bad })), null, JSON.stringify(bad));
  }
});

test("ONE-180 the web may post an item edit", () => {
  assert.equal(allowedPost("/org/stock/items"), true);
});

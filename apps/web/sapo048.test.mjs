import { test } from "node:test";
import assert from "node:assert/strict";
import { sapoSource } from "./app/lib/forms.mjs";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  return data;
}

const GOOD = { name: "Sản phẩm (Sapo)", entity: "products", store: " ThanhDuc.mysapo.net ", api_key: "a1b2c3d4e5f6a7b8c9d0", api_secret: "f0e1d2c3b4a5968778695a4b" };

test("NC-048-W2 Sapo source form", () => {
  assert.deepEqual(sapoSource(form(GOOD)), {
    kind: "sapo", entity: "products", name: "Sản phẩm (Sapo)", config: { store: "thanhduc" }, secret: "a1b2c3d4e5f6a7b8c9d0:f0e1d2c3b4a5968778695a4b",
  });
  for (const bad of [{ entity: "receivables" }, { entity: "order_lines" }, { store: "evil.com" }, { store: "" },
    { api_key: "short" }, { api_key: "has:colon1234567890" }, { api_secret: "" }, { name: "" }]) {
    assert.equal(sapoSource(form({ ...GOOD, ...bad })), null, JSON.stringify(bad));
  }
});

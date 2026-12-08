import { test } from "node:test";
import assert from "node:assert/strict";
import { kiotvietSource } from "./app/lib/forms.mjs";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  return data;
}

const GOOD = { name: "Sản phẩm (KiotViet)", entity: "products", retailer: " ThanhDuc ", client_id: "0f1e2d3c-aaaa", client_secret: "Sup3rS3cret" };

test("NC-048-W1 KiotViet source form", () => {
  assert.deepEqual(kiotvietSource(form(GOOD)), {
    kind: "kiotviet", entity: "products", name: "Sản phẩm (KiotViet)", config: { retailer: "thanhduc" }, secret: "0f1e2d3c-aaaa:Sup3rS3cret",
  });
  for (const bad of [{ entity: "order_lines" }, { entity: "search_terms" }, { retailer: "a/b" }, { retailer: "" },
    { client_id: "short" }, { client_id: "has:colon1" }, { client_secret: "" }, { name: "" }]) {
    assert.equal(kiotvietSource(form({ ...GOOD, ...bad })), null, JSON.stringify(bad));
  }
});

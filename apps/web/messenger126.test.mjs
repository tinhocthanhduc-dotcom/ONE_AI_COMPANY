import { test } from "node:test";
import assert from "node:assert/strict";
import { allowedPost } from "./app/lib/api.mjs";
import { OPS, fromMessenger } from "./app/lib/inquiries.mjs";

const ID = "11111111-2222-4333-8444-555555555555";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  return data;
}

test("NC-126-W1 fill in the phone or tax code later", () => {
  assert.deepEqual(OPS.contact(form({ inquiry_id: ID, phone: "0912 345 678", tax_code: "" })),
    [`/org/inquiries/${ID}/contact`, { phone: "0912 345 678" }, "inquiry_contact"]);
  assert.deepEqual(OPS.contact(form({ inquiry_id: ID, tax_code: "0312 345 678" }))[1], { tax_code: "0312345678" });
  for (const bad of [{}, { phone: "" }, { phone: "abc" }, { tax_code: "12" }, { inquiry_id: "x", phone: "0912345678" }]) {
    assert.equal(OPS.contact(form({ inquiry_id: ID, ...bad })), null, JSON.stringify(bad));
  }
  assert.ok(allowedPost(`/org/inquiries/${ID}/contact`));
  assert.ok(!allowedPost(`/org/inquiries/${ID}/contactx`));
});

test("NC-126-W2 Messenger inquiries recognised", () => {
  assert.ok(fromMessenger({ source: "facebook", source_detail: "Messenger" }));
  assert.ok(!fromMessenger({ source: "facebook", source_detail: "" }));
  assert.ok(!fromMessenger(null));
});

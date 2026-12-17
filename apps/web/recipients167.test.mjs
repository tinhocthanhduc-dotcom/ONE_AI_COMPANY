import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { allowedDelete } from "./app/lib/api.mjs";

const ID = "0f6e2c1a-1111-4222-8333-944455556666";

test("ONE-167 only the recipient of one order can be erased", () => {
  assert.equal(allowedDelete(`/org/orders/${ID}/recipient`), true);
  for (const bad of ["/org/orders/x/recipient", `/org/orders/${ID}`, `/org/orders/${ID}/recipient/x`, "/org/orders"]) {
    assert.equal(allowedDelete(bad), false, bad);
  }
});

test("ONE-167 recipient page: owner only, one order, owner erases with XOA, nothing listed in bulk", () => {
  const page = readFileSync("app/orders/[id]/page.js", "utf8");
  assert.match(page, /if \(role !== "owner"\) \{/);
  assert.doesNotMatch(page, /role !== "admin"/);
  assert.match(page, /r\.status === 429/);
  assert.match(page, /isUuid\(id\)/);
  assert.match(page, /role === "owner" \? \(\s*<form method="post" action="\/actions\/order-recipient-erase">/);
  const list = readFileSync("app/orders/page.js", "utf8");
  assert.doesNotMatch(list, /recipient\//);
  assert.match(list, /withRecipient = role === "owner" &&/);
  assert.match(list, /href=\{`\/orders\/\$\{o\.id\}`\}/);
  const action = readFileSync("app/actions/order-recipient-erase/route.js", "utf8");
  assert.match(action, /field\(form, "confirm", 10\) !== "XOA"/);
});

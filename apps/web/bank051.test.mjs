import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { allowedPost } from "./app/lib/api.mjs";
import { OPS } from "./app/lib/ledger.mjs";

const ID = "3e18aa97-3a6a-40eb-8343-0e7a1f2d6b23";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  return data;
}

test("NC-051-W1 bank assign/ignore forms build only the two allowed paths", () => {
  const assign = OPS["bank-assign"](form({ id: ID, invoice_id: ID }));
  assert.deepEqual(assign, [`/org/ledger/bank-transactions/${ID}/assign`, { invoice_id: ID }]);
  const ignore = OPS["bank-ignore"](form({ id: ID, reason: " Hoàn tiền " }));
  assert.deepEqual(ignore, [`/org/ledger/bank-transactions/${ID}/ignore`, { reason: "Hoàn tiền" }]);
  for (const built of [assign, ignore]) assert.ok(allowedPost(built[0]));
  assert.equal(OPS["bank-assign"](form({ id: "../x", invoice_id: ID })), null);
  assert.equal(OPS["bank-assign"](form({ id: ID })), null);
  assert.equal(OPS["bank-ignore"](form({ id: ID, reason: "  " })), null);
  assert.ok(!allowedPost("/webhooks/bank/sepay"));
  assert.ok(!allowedPost(`/org/ledger/bank-transactions/${ID}/match`));
  assert.ok(!allowedPost("/org/ledger/bank-transactions"));
});

test("NC-051-W2 ledger page lists transfers, owner-only actions, text only", () => {
  const page = readFileSync("app/ledger/page.js", "utf8");
  assert.match(page, /"bank-transactions"\]\.map/);
  assert.match(page, /\{owner \? <td>\{b\.status === "unmatched" \? \(/);
  assert.doesNotMatch(page, /dangerouslySetInnerHTML/);
  assert.match(page, /số tiền bằng đúng số còn nợ/);
});

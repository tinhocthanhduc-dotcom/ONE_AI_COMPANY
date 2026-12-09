import { test } from "node:test";
import assert from "node:assert/strict";
import { allowedPost } from "./app/lib/api.mjs";
import { OPS } from "./app/lib/leads.mjs";

const ID = "11111111-2222-4333-8444-555555555555";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  return data;
}

test("NC-057-W1 lead forms", () => {
  assert.deepEqual(OPS.lead(form({ business_name: " Tiệm A ", contact: "a@b.vn", source: "referral", next_action_on: "2026-12-20" })),
    ["/org/one-leads", { business_name: "Tiệm A", contact: "a@b.vn", source: "referral", contact_name: "", industry: "", need: "", next_action_on: "2026-12-20" }, "lead_added"]);
  assert.equal(OPS.lead(form({ business_name: "A", contact: "a@b.vn", source: "website_form" })), null);
  assert.equal(OPS.stage(form({ lead_id: ID, stage: "lost" })), null);
  assert.deepEqual(OPS.stage(form({ lead_id: ID, stage: "lost", lost_reason: "Đắt" })), [`/org/one-leads/${ID}/stage`, { stage: "lost", lost_reason: "Đắt" }, "lead_stage"]);
  assert.equal(OPS.stage(form({ lead_id: ID, stage: "new" })), null);
  assert.equal(OPS.stage(form({ lead_id: ID, stage: "proposal", ledger_customer_id: ID })), null);
  assert.deepEqual(OPS.stage(form({ lead_id: ID, stage: "won", ledger_customer_id: ID }))[1], { stage: "won", ledger_customer_id: ID });
  assert.deepEqual(OPS.follow(form({ lead_id: ID, next_action_on: "", note: "" }))[1], { next_action_on: null, note: "" });
  assert.equal(OPS.consent(form({ lead_id: "x" })), null);
  for (const path of ["/org/one-leads", `/org/one-leads/${ID}/stage`, `/org/one-leads/${ID}/follow-up`, `/org/one-leads/${ID}/consent`]) assert.ok(allowedPost(path), path);
  assert.ok(!allowedPost(`/org/one-leads/${ID}/delete`));
  // ONE-064: erasure needs the explicit confirm field.
  assert.deepEqual(OPS.erase(form({ lead_id: ID, confirm: "1" })), [`/org/one-leads/${ID}/erase`, {}, "lead_erased"]);
  assert.equal(OPS.erase(form({ lead_id: ID })), null);
  assert.ok(allowedPost(`/org/one-leads/${ID}/erase`));
});

import { test } from "node:test";
import assert from "node:assert/strict";
import { allowedPost } from "./app/lib/api.mjs";
import { OPS, leadReplyDrafts } from "./app/lib/leads.mjs";
import { sendableDrafts } from "./app/lib/outbound.mjs";
import { reportView } from "./app/lib/report.mjs";

const ID = "11111111-2222-4333-8444-555555555555";
const LEAD = "22222222-3333-4444-8555-666666666666";
const ROW = { id: ID, kind: "sales", report: { mode: "one_leads", summary: "Hai khách", skipped_blocked: 1, drafts: [
  { lead_id: LEAD, customer_name: "Nhà sách", plan_code: "KHOIDAU", plan_price_minor: 1490000, subject: "Chào", message: "Chào chị" },
  { lead_id: "bad", customer_name: "X", subject: "a", message: "b" }] } };

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  return data;
}

test("NC-067-W1 lead reply form", () => {
  const good = { lead_id: LEAD, report_id: ID, draft_index: "0", subject: " Chào ", body: "Dòng 1\r\nDòng 2" };
  assert.deepEqual(OPS.reply(form(good)), [`/org/one-leads/${LEAD}/reply/prepare`,
    { report_id: ID, draft_index: 0, subject: "Chào", body: "Dòng 1\nDòng 2" }, "prepared"]);
  for (const bad of [{ lead_id: "x" }, { report_id: "x" }, { draft_index: "100" }, { subject: "" }, { subject: "a\nBcc: x" },
    { body: " " }, { body: "a\u0000b" }]) {
    assert.equal(OPS.reply(form({ ...good, ...bad })), null, JSON.stringify(bad));
  }
  // No recipient field: the API takes the lead's own address.
  assert.ok(!("to" in OPS.reply(form({ ...good, to: "ke.la@example.com" }))[1]));
  assert.ok(allowedPost(`/org/one-leads/${LEAD}/reply/prepare`));
});

test("NC-067-W2 lead replies are not offered in the free-address e-mail form", () => {
  assert.deepEqual(sendableDrafts(ROW), []);
  const drafts = leadReplyDrafts(ROW);
  assert.equal(drafts.length, 1);
  assert.equal(drafts[0].leadId, LEAD);
  assert.deepEqual(leadReplyDrafts({ ...ROW, report: { ...ROW.report, mode: undefined } }), []);
  const view = reportView({ id: ID, kind: "sales", report: ROW.report });
  assert.match(JSON.stringify(view), /Trả lời khách tiềm năng/);
  assert.match(JSON.stringify(view), /Bỏ qua 1 khách/);
});

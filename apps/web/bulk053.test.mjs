import { test } from "node:test";
import assert from "node:assert/strict";
import { allowedDelete, allowedPost } from "./app/lib/api.mjs";
import { WEB_DECIDABLE } from "./app/lib/forms.mjs";
import { MAX_BULK_SUBJECT, brevoConnectionBody, bulkBody, bulkSummary } from "./app/lib/outbound.mjs";

const ID = "11111111-2222-4333-8444-555555555555";
const KEY = "xkeysib-" + "a1".repeat(32) + "-" + "B".repeat(16);

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  return data;
}

test("NC-053-W1 bulk e-mail form", () => {
  assert.deepEqual(bulkBody(form({ report_id: ID, draft_index: "0", subject: " Ưu đãi ", body: "Chào\r\nbạn " })),
    { report_id: ID, draft_index: 0, subject: "Ưu đãi", body: "Chào\nbạn" });
  for (const bad of [{ subject: "" }, { subject: "x".repeat(MAX_BULK_SUBJECT + 1) }, { subject: "a\nBcc: x" }, { body: " " },
    { body: "a\u0000b" }, { report_id: "x" }, { draft_index: "999" }]) {
    assert.equal(bulkBody(form({ report_id: ID, draft_index: "0", subject: "ok", body: "ok", ...bad })), null, JSON.stringify(bad));
  }
  assert.equal(bulkSummary("brevo:12/15"), "đã gửi 12/15 người");
  assert.equal(bulkSummary("<script>"), "");
});

test("NC-053-W2 Brevo connection form and allowlist", () => {
  const good = { sender_email: "shop@example.invalid", sender_name: "Thành Đức", phone: "028 1234 5678", address: "15 Đường Số 1", api_key: KEY };
  assert.deepEqual(brevoConnectionBody(form(good)), { ...good, website: "" });
  for (const bad of [{ api_key: "x".repeat(40) }, { sender_email: "nope" }, { phone: "abc" }, { sender_name: "<b>" },
    { address: "" }, { website: "javascript:alert(1)" }]) {
    assert.equal(brevoConnectionBody(form({ ...good, ...bad })), null, JSON.stringify(bad));
  }
  assert.ok(allowedPost("/org/outbound/email-bulk/prepare") && allowedPost("/org/channels/brevo"));
  assert.ok(allowedDelete("/org/channels/brevo"));
  assert.ok(WEB_DECIDABLE.includes("outbound.email_bulk"));
});

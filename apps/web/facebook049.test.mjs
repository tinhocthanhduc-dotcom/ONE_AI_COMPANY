import { test } from "node:test";
import assert from "node:assert/strict";
import { allowedDelete, allowedPost } from "./app/lib/api.mjs";
import { WEB_DECIDABLE } from "./app/lib/forms.mjs";
import { facebookBody, facebookConnectionBody, facebookDrafts, MAX_FB_MESSAGE } from "./app/lib/outbound.mjs";

const ID = "11111111-2222-4333-8444-555555555555";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  return data;
}

test("NC-049-W1 Facebook post form", () => {
  assert.deepEqual(facebookBody(form({ report_id: ID, draft_index: "0", message: " Xin chào\r\nbạn ", publish_at: "2026-12-20T09:30" })),
    { report_id: ID, draft_index: 0, message: "Xin chào\nbạn", publish_at: "2026-12-20T09:30:00+07:00" });
  for (const bad of [{ message: "" }, { message: "x".repeat(MAX_FB_MESSAGE + 1) }, { message: "a\u0000b" }, { publish_at: "mai" },
    { report_id: "x" }, { draft_index: "999" }]) {
    assert.equal(facebookBody(form({ report_id: ID, draft_index: "0", message: "ok", ...bad })), null, JSON.stringify(bad));
  }
  const drafts = facebookDrafts({ id: ID, kind: "marketing", report: { drafts: [{ title: "Tiêu đề", body: "Nội dung" }] } });
  assert.deepEqual(drafts, [{ index: 0, title: "Tiêu đề", message: "Tiêu đề\n\nNội dung" }]);
});

test("NC-049-W2 Facebook connection form and allowlist", () => {
  const token = "EAAB" + "x".repeat(60);
  assert.deepEqual(facebookConnectionBody(form({ page_id: " 102938475610 ", page_name: "Thành Đức", access_token: token })),
    { page_id: "102938475610", page_name: "Thành Đức", access_token: token });
  for (const bad of [{ page_id: "abc" }, { access_token: "short" }, { page_name: "<b>" }]) {
    assert.equal(facebookConnectionBody(form({ page_id: "102938475610", access_token: token, ...bad })), null, JSON.stringify(bad));
  }
  assert.ok(allowedPost("/org/outbound/facebook/prepare") && allowedPost("/org/channels/facebook"));
  assert.ok(allowedDelete("/org/channels/facebook") && !allowedDelete("/org/channels/other"));
  assert.ok(WEB_DECIDABLE.includes("outbound.facebook_page"));
});

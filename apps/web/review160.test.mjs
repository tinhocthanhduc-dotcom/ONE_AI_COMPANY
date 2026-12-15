import { test } from "node:test";
import assert from "node:assert/strict";
import { allowedPost } from "./app/lib/api.mjs";
import { OFF_BY_DEFAULT, SCOPES } from "./app/lib/apps.mjs";
import { OPS, replyNote } from "./app/lib/support.mjs";

const ID = "11111111-2222-4333-8444-555555555555";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  return data;
}

test("NC-160-W1 owner approves a Google review reply, cancel", () => {
  assert.deepEqual(OPS.review_reply(form({ review_id: ID, body: " Cảm ơn anh/chị " })),
    [`/org/support/reviews/${ID}/reply`, { body: "Cảm ơn anh/chị" }, "review_reply_queued"]);
  for (const bad of [{ body: "" }, { body: "x".repeat(4001) }, { review_id: "x" }]) {
    assert.equal(OPS.review_reply(form({ review_id: ID, body: "ok", ...bad })), null, JSON.stringify(bad));
  }
  assert.deepEqual(OPS.review_reply_cancel(form({ review_id: ID })), [`/org/support/reviews/${ID}/reply/cancel`, {}, "review_reply_cancelled"]);
  assert.ok(allowedPost(`/org/support/reviews/${ID}/reply`) && allowedPost(`/org/support/reviews/${ID}/reply/cancel`));
  assert.ok(!allowedPost(`/org/support/reviews/${ID}/reply/post`));
});

test("NC-160-W2 reply state notes", () => {
  assert.equal(replyNote(null), "");
  assert.equal(replyNote({ status: "queued" }), "Đã duyệt, chờ app đăng");
  assert.equal(replyNote({ status: "failed", error: "quota" }), "App đăng không được: Google từ chối do hạn mức");
  assert.equal(replyNote({ status: "failed", error: "other_code" }), "App đăng không được: other_code");
  assert.equal(replyNote({ status: "weird" }), "");
});

test("NC-160-W3 app scopes for reviews", () => {
  assert.ok(SCOPES["reviews.write"] && SCOPES["reviews.reply"]);
  assert.ok(OFF_BY_DEFAULT.includes("reviews.reply") && !OFF_BY_DEFAULT.includes("reviews.write"));
});

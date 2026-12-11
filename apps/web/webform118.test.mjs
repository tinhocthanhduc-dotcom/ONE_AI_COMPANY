import { test } from "node:test";
import assert from "node:assert/strict";
import { allowedDelete, allowedPost } from "./app/lib/api.mjs";
import { webFormBody, webFormStatus } from "./app/lib/outbound.mjs";

const FEED = "https://shop.example.invalid/wp-json/thanhduc-tools/v1/one/yeu-cau";
const KEY = "k".repeat(40);

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  return data;
}

test("NC-118-W1 web form connection form", () => {
  assert.deepEqual(webFormBody(form({ feed_url: ` ${FEED} `, key: ` ${KEY} ` })), { feed_url: FEED, key: KEY });
  for (const bad of [{ feed_url: "http://shop.example.invalid/x" }, { feed_url: FEED + "?key=1" }, { feed_url: "https://u:p@a.invalid/" },
    { feed_url: "https://a.invalid:8443/" }, { feed_url: "not a url" }, { key: "short" }, { key: "has space " + "k".repeat(30) }]) {
    assert.equal(webFormBody(form({ feed_url: FEED, key: KEY, ...bad })), null, JSON.stringify(bad));
  }
});

test("NC-118-W2 status in words and allowlist", () => {
  assert.equal(webFormStatus(null), "chưa đọc lần nào");
  assert.equal(webFormStatus({ checked_at: "x", error_code: "unauthorized" }), "lỗi: web từ chối khóa (khóa sai hoặc đã đổi)");
  assert.equal(webFormStatus({ checked_at: "x", error_code: "<b>" }), "lỗi: không rõ");
  assert.equal(webFormStatus({ checked_at: "x", error_code: null, last_created: 2, total_created: 9 }),
    "đọc tốt · lần này 2 yêu cầu mới · tổng 9");
  assert.ok(allowedPost("/org/channels/web-form") && allowedDelete("/org/channels/web-form"));
  assert.ok(!allowedPost("/org/channels/web-form/status"));
});

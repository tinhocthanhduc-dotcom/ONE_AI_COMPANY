import { test } from "node:test";
import assert from "node:assert/strict";
import { googleBusinessSource, taskInput } from "./app/lib/forms.mjs";
import { reportView } from "./app/lib/report.mjs";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  return data;
}

const GOOD = { name: "Đánh giá Google", account_id: " 123 ", location_id: "456",
  client_id: "123456789012-abcdefghijklmnop.apps.googleusercontent.com", client_secret: "GOCSPX-" + "s".repeat(28),
  refresh_token: "1//0g" + "r".repeat(60) };

test("NC-055-W1 Google Business source form", () => {
  const body = googleBusinessSource(form(GOOD));
  assert.equal(body.kind, "google_business");
  assert.equal(body.entity, "reviews");
  assert.equal(body.source_ref, "accounts/123/locations/456");
  assert.deepEqual(JSON.parse(body.secret), { client_id: GOOD.client_id, client_secret: GOOD.client_secret, refresh_token: GOOD.refresh_token });
  for (const bad of [{ account_id: "abc" }, { location_id: "" }, { client_id: "x@gmail.com" }, { client_secret: "short" },
    { refresh_token: "a b" }, { name: "" }]) {
    assert.equal(googleBusinessSource(form({ ...GOOD, ...bad })), null, JSON.stringify(bad));
  }
});

test("NC-055-W2 review drafts shown, reviews input", () => {
  const view = reportView({ kind: "customer_care", report: { as_of: "2026-12-09T03:00:00+00:00", summary: "s", drafts: [],
    review_drafts: [{ ref: "r1", rating: 2, reply: "Xin lỗi anh/chị", templates: [], needs_owner: true }],
    metrics: { open: 0, reviews: { days: 90, total: 4, unanswered: 1, unanswered_low: 1 } } } });
  assert.match(view.items[0].label, /Đánh giá Google 2 sao.*CẦN CHỦ XEM/);
  assert.match(view.items[0].detail, /dán trả lời trên Google/);
  assert.ok(view.notes.some((n) => n.includes("chưa trả lời 1")));
  assert.deepEqual(taskInput("customer_care", form({ max_reviews: "0" })), { max_reviews: 0 });
  assert.equal(taskInput("customer_care", form({ max_reviews: "31" })), null);
});

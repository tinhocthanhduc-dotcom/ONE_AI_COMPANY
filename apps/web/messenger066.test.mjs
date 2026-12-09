import { test } from "node:test";
import assert from "node:assert/strict";
import { WEB_DECIDABLE, messengerSource, taskInput } from "./app/lib/forms.mjs";
import { MAX_MESSENGER, messengerBody, messengerDrafts } from "./app/lib/outbound.mjs";
import { reportView } from "./app/lib/report.mjs";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  return data;
}

const REPORT = "3f2504e0-4f89-41d3-9a0c-0305e82c3301";
const CONV = "6fa459ea-ee8a-4ca4-894e-db77e160355e";
const TOKEN = "EAAB" + "x".repeat(120);

test("NC-066-W1 Messenger source form", () => {
  const body = messengerSource(form({ name: "Messenger", page_id: " 102938475610 ", access_token: TOKEN }));
  assert.deepEqual(body, { kind: "facebook_messenger", entity: "conversations", name: "Messenger", config: { page_id: "102938475610" }, secret: TOKEN });
  for (const bad of [{ page_id: "abc" }, { access_token: "short" }, { name: "" }]) {
    assert.equal(messengerSource(form({ name: "Messenger", page_id: "102938475610", access_token: TOKEN, ...bad })), null, JSON.stringify(bad));
  }
});

test("NC-066-W2 chat drafts become a prepare body, never with an id the API did not give", () => {
  const row = { id: REPORT, kind: "customer_care", report: { chat_drafts: [
    { ref: "m1", conversation_id: CONV, reply: "Dạ shop còn hàng ạ", window_closes_at: "2026-12-10T03:00:00+00:00" },
    { ref: "m2", conversation_id: "not-a-uuid", reply: "x" },
    { ref: "m3", conversation_id: CONV, reply: "   " }] } };
  const drafts = messengerDrafts(row);
  assert.equal(drafts.length, 1);
  assert.equal(drafts[0].index, 0);
  assert.deepEqual(messengerDrafts({ ...row, kind: "marketing" }), []);
  assert.deepEqual(messengerBody(form({ report_id: REPORT, draft_index: "0", message: " Dạ\r\nvâng " })),
    { report_id: REPORT, draft_index: 0, message: "Dạ\nvâng" });
  for (const bad of [{ message: "x".repeat(MAX_MESSENGER + 1) }, { message: "a\u0000b" }, { draft_index: "x" }, { report_id: "1" }, { message: " " }]) {
    assert.equal(messengerBody(form({ report_id: REPORT, draft_index: "0", message: "ok", ...bad })), null, JSON.stringify(bad));
  }
  assert.ok(WEB_DECIDABLE.includes("outbound.facebook_message"));
});

test("NC-066-W3 report shows chat drafts and window counts; task input", () => {
  const view = reportView({ kind: "customer_care", report: { as_of: "2026-12-09T03:00:00+00:00", summary: "s", drafts: [],
    chat_drafts: [{ ref: "m1", category: "price", priority: "high", reply: "Dạ shop còn hàng", templates: [], needs_owner: false }],
    metrics: { open: 0, messenger: { waiting: 3, window_open: 2, window_closed: 1, window_hours: 24 } } } });
  assert.match(view.items[0].label, /Messenger · Hỏi giá.*m1/);
  assert.match(view.items[0].detail, /chủ duyệt mới gửi/);
  assert.ok(view.notes.some((n) => n.includes("Messenger đang chờ: 3")));
  assert.deepEqual(taskInput("customer_care", form({ max_chats: "0" })), { max_chats: 0 });
  assert.equal(taskInput("customer_care", form({ max_chats: "31" })), null);
});

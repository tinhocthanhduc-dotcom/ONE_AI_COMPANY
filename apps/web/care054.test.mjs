import { test } from "node:test";
import assert from "node:assert/strict";
import { allowedPost } from "./app/lib/api.mjs";
import { AGENT_ROLES, ROLE_LABELS, taskInput } from "./app/lib/forms.mjs";
import { sendableDrafts } from "./app/lib/outbound.mjs";
import { reportView } from "./app/lib/report.mjs";
import { OPS, minutes } from "./app/lib/support.mjs";

const ID = "11111111-2222-4333-8444-555555555555";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  return data;
}

test("NC-054-W1 support forms", () => {
  assert.deepEqual(OPS.ticket(form({ channel: "zalo", message: " Hỏi giá ", customer_label: "", received_at: "2026-12-09T09:30" })),
    ["/org/support/tickets", { channel: "zalo", message: "Hỏi giá", customer_label: "", received_at: "2026-12-09T09:30:00+07:00" }, "support_ticket_added"]);
  for (const bad of [{ channel: "sms" }, { message: "" }, { category: "x" }, { received_at: "mai" }, { message: "x".repeat(2001) }]) {
    assert.equal(OPS.ticket(form({ channel: "zalo", message: "ok", ...bad })), null, JSON.stringify(bad));
  }
  assert.deepEqual(OPS.answer(form({ ticket_id: ID, reply: "" })), [`/org/support/tickets/${ID}/answer`, { reply: "" }, "support_answered"]);
  assert.equal(OPS.close(form({ ticket_id: "x" })), null);
  assert.equal(OPS.template(form({ topic: "Giờ", question: "Mấy giờ?", answer: "" })), null);
  for (const path of ["/org/support/tickets", `/org/support/tickets/${ID}/answer`, `/org/support/tickets/${ID}/close`,
    "/org/support/templates", `/org/support/templates/${ID}/retire`]) assert.ok(allowedPost(path), path);
  assert.ok(!allowedPost(`/org/support/tickets/${ID}/reopen`));
  assert.equal(minutes(90), "2 giờ");
  assert.equal(minutes(null), "chưa có");
});

test("NC-054-W2 Customer Care agent and report", () => {
  assert.ok(AGENT_ROLES.includes("customer_care") && ROLE_LABELS.customer_care);
  assert.deepEqual(taskInput("customer_care", form({ max_tickets: "5", note: " gấp " })), { max_tickets: 5, note: "gấp" });
  assert.equal(taskInput("customer_care", form({ max_tickets: "99" })), null);
  const row = { id: ID, kind: "customer_care", report: { summary: "Tóm tắt", metrics: { open: 2 },
    drafts: [{ ref: "t1", category: "price", priority: "high", subject: "Phản hồi", reply: "Dạ <b>cảm ơn</b>", templates: ["Giờ"] }] } };
  const view = reportView(row);
  assert.equal(view.kind, "Chăm sóc khách");
  assert.match(view.items[0].detail, /cảm ơn/);
  assert.match(view.badge, /không tự gửi/);
  assert.deepEqual(sendableDrafts(row).map((d) => [d.subject, d.body]), [["Phản hồi", "Dạ <b>cảm ơn</b>"]]);
});

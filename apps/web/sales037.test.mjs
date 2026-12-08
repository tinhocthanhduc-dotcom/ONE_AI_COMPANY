import { test } from "node:test";
import assert from "node:assert/strict";
import { AGENT_ROLES, ROLE_LABELS, taskInput } from "./app/lib/forms.mjs";
import { reportView } from "./app/lib/report.mjs";

const XSS = '<img src=x onerror="alert(1)"><script>alert(2)</script>';

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  return data;
}

test("NC-037-W1 Sales role is offered and its input follows the API limits", () => {
  assert.ok(AGENT_ROLES.includes("sales") && ROLE_LABELS.sales);
  assert.deepEqual(taskInput("sales", form({})), {});
  assert.deepEqual(taskInput("sales", form({ as_of: "", lead_days: "", offer: "  " })), {});
  assert.deepEqual(taskInput("sales", form({ as_of: "2026-11-30", lead_days: "0", default_cycle_days: "30", max_customers: "15", offer: " Giảm 5% ", note: "Giọng thân mật" })),
    { as_of: "2026-11-30", lead_days: 0, default_cycle_days: 30, max_customers: 15, offer: "Giảm 5%", note: "Giọng thân mật" });
  for (const bad of [{ as_of: "30/11/2026" }, { lead_days: "61" }, { lead_days: "-1" }, { lead_days: "1.5" }, { default_cycle_days: "6" },
    { max_customers: "16" }, { max_customers: "0" }, { offer: "x".repeat(201) }, { note: "x".repeat(501) }]) {
    assert.equal(taskInput("sales", form(bad)), null, JSON.stringify(bad));
  }
});

test("NC-037-W2 sales drafts render as text and are marked unsent", () => {
  const view = reportView({ id: "r", kind: "sales", actual_minor: 40, report: {
    as_of: "2026-11-30", summary: XSS, candidates_total: 3, truncated: true, notes: [XSS],
    drafts: [{ customer_name: XSS, kind: "due", last_order_date: "2026-10-31", cycle_days: 30, subject: XSS, message: XSS,
      next_step: XSS, overdue_receivable_minor: 400000, quote: { total_minor: 590000, lines: [] } }, { kind: "x" }, null] } });
  assert.equal(view.kind, "Sales / CSKH");
  assert.match(view.badge, /CHƯA GỬI/);
  assert.equal(view.items.length, 3);
  assert.match(view.items[0].detail, /590\.000 đ/);
  assert.match(view.items[0].detail, /nợ quá hạn 400\.000 đ/);
  assert.ok(view.notes.some((n) => n.startsWith("Chỉ hiện 3/3 khách")));
  for (const row of [{ kind: "sales", report: { drafts: "not a list" } }, { kind: "sales", report: null }]) {
    const v = reportView(row);
    assert.deepEqual(v.items, []);
  }
  const strings = JSON.stringify(view);
  assert.equal(typeof strings, "string");
});

import { test } from "node:test";
import assert from "node:assert/strict";
import { AGENT_ROLES, ROLE_LABELS, taskInput } from "./app/lib/forms.mjs";
import { reportView } from "./app/lib/report.mjs";
import { scheduleBody } from "./app/lib/schedule.mjs";

const XSS = '<img src=x onerror="alert(1)"><script>alert(2)</script>';
const ID = "3e18aa97-3a6a-40eb-8343-0e7a1f2d6b23";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) {
    for (const item of Array.isArray(v) ? v : [v]) data.append(k, item);
  }
  return data;
}

test("NC-041-W1 Strategy, Product and Engineering are offered with the API limits", () => {
  for (const role of ["strategy", "product", "engineering"]) assert.ok(AGENT_ROLES.includes(role) && ROLE_LABELS[role]);
  for (const role of ["strategy", "product", "engineering"]) assert.deepEqual(taskInput(role, form({ focus: "  " })), {});
  assert.deepEqual(taskInput("strategy", form({ as_of: "2026-12-01", horizon: "quarter", lookback_months: "6", max_goals: "2", focus: " Khách sỉ " })),
    { as_of: "2026-12-01", horizon: "quarter", lookback_months: 6, max_goals: 2, focus: "Khách sỉ" });
  assert.deepEqual(taskInput("product", form({ as_of: "2026-11-30", review_days: "60", max_ideas: "3" })), { as_of: "2026-11-30", review_days: 60, max_ideas: 3 });
  assert.deepEqual(taskInput("engineering", form({ as_of: "2026-11-30", review_days: "7" })), { review_days: 7 });
  for (const [role, bad] of [["strategy", { horizon: "year" }], ["strategy", { lookback_months: "13" }], ["strategy", { max_goals: "0" }],
    ["strategy", { as_of: "1/12/2026" }], ["product", { review_days: "29" }], ["product", { max_ideas: "11" }],
    ["engineering", { review_days: "6" }], ["engineering", { focus: "x".repeat(501) }]]) {
    assert.equal(taskInput(role, form(bad)), null, `${role} ${JSON.stringify(bad)}`);
  }
});

test("NC-041-W2 schedules for the new roles; dates come from the scheduler", () => {
  const base = { title: "Mục tiêu tháng", cadence: "monthly", month_day: "1", time: "07:00" };
  assert.deepEqual(scheduleBody(form({ ...base, horizon: "month", as_of: "2026-01-01" }), { id: ID, role_key: "strategy", status: "active" }).input,
    { horizon: "month" });
  assert.deepEqual(scheduleBody(form({ ...base, review_days: "90" }), { id: ID, role_key: "product", status: "active" }).input, { review_days: 90 });
  assert.deepEqual(scheduleBody(form({ ...base, max_ideas: "3" }), { id: ID, role_key: "engineering", status: "active" }).input, { max_ideas: 3 });
  assert.equal(scheduleBody(form({ ...base, horizon: "year" }), { id: ID, role_key: "strategy", status: "active" }), null);
});

test("NC-041-W3 strategy, product and engineering reports render as text", () => {
  const s = reportView({ id: "r", kind: "strategy", actual_minor: 40, report: {
    horizon: "month", target_period: { from: "2026-12-01", to: "2026-12-31" }, window: { from: "2026-09-01", to: "2026-11-30", months: 3 },
    summary: XSS, goals: [{ metric: "baseline.sales.revenue_minor", baseline: 233333, target: 280000, change_percent: 20, title: XSS, rationale: "Lý do", actions: ["Gọi khách"] }],
    observations: [{ metric: "baseline.sales.orders", value: 4, comment: "Ổn" }], risks: [] } });
  assert.equal(s.kind, "Strategy");
  assert.match(s.badge, /ĐỀ XUẤT/);
  assert.ok(s.items[0].label.includes(XSS) && s.items[0].detail.includes("233.333 đ") && s.items[0].detail.includes("(+20%)"));
  assert.ok(s.notes[0].startsWith("baseline.sales.orders = 4"));
  const p = reportView({ id: "r", kind: "product", actual_minor: 0, report: {
    as_of: "2026-11-30", summary: "Tóm tắt", ideas: [{ kind: "bundle", title: "Combo", problem: "A", proposal: "B", about: ["Mực", XSS], priority: "high", effort: "low" }],
    products: [{ label: "Mực", revenue_minor: 3000, previous_revenue_minor: 1000 }] } });
  assert.equal(p.kind, "Product");
  assert.ok(p.items[0].label.startsWith("[Combo]") && p.items[0].detail.includes(XSS));
  assert.ok(p.notes.includes("Mực: 3.000 đ (kỳ trước 1.000 đ)"));
  const e = reportView({ id: "r", kind: "engineering", actual_minor: 0, report: {
    window: { from: "2026-11-08T00:00:00+00:00", to: "2026-12-08T00:00:00+00:00" }, summary: "Tóm tắt",
    proposals: [{ area: "agents", title: XSS, problem: "A", proposal: "B", verify: "C", priority: "low", values: { "audit.agent.output_rejected": 2, "cost.actual_minor": 500 } }] } });
  assert.equal(e.kind, "Engineering");
  assert.match(e.badge, /không sửa code/);
  assert.equal(e.title, "Đề xuất kỹ thuật 2026-11-08 → 2026-12-08");
  assert.ok(e.items[0].detail.includes("audit.agent.output_rejected = 2") && e.items[0].detail.includes("cost.actual_minor = 500 đ"));
  for (const bad of [null, "x", [], { goals: "x", ideas: 5, proposals: {} }]) {
    for (const kind of ["strategy", "product", "engineering"]) assert.ok(reportView({ kind, report: bad }).title !== undefined);
  }
});

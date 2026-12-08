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

test("NC-040-W1 Marketing and Operations roles are offered with the API limits", () => {
  for (const role of ["marketing", "operations"]) assert.ok(AGENT_ROLES.includes(role) && ROLE_LABELS[role]);
  assert.deepEqual(taskInput("marketing", form({})), {});
  assert.deepEqual(taskInput("marketing", form({ topic: " Dịch vụ mới ", formats: ["social", "blog"], max_drafts: "3",
    keywords: " a, b ,, c ", use_top_products: "no", note: "" })),
  { topic: "Dịch vụ mới", formats: ["blog", "social"], max_drafts: 3, keywords: ["a", "b", "c"], use_top_products: false });
  for (const bad of [{ formats: ["email"] }, { formats: ["blog", "blog"] }, { max_drafts: "6" }, { max_drafts: "1" },
    { keywords: Array(11).fill("k").join(",") }, { keywords: "x".repeat(61) }, { use_top_products: "maybe" }, { topic: "x".repeat(301) }]) {
    assert.equal(taskInput("marketing", form(bad)), null, JSON.stringify(bad));
  }
  assert.deepEqual(taskInput("operations", form({ as_of: "", sales_days: "", note: "  " })), {});
  assert.deepEqual(taskInput("operations", form({ as_of: "2026-11-30", sales_days: "60", cover_days: "7", target_days: "21", slow_days: "120", max_items: "5", note: "Kho chính" })),
    { as_of: "2026-11-30", sales_days: 60, cover_days: 7, target_days: 21, slow_days: 120, max_items: 5, note: "Kho chính" });
  for (const bad of [{ sales_days: "6" }, { cover_days: "0" }, { slow_days: "13" }, { max_items: "31" }, { cover_days: "20", target_days: "10" },
    { as_of: "30/11/2026" }, { cover_days: "1.5" }]) {
    assert.equal(taskInput("operations", form(bad)), null, JSON.stringify(bad));
  }
});

test("NC-040-W2 schedules for Marketing and Operations; Operations date comes from the scheduler", () => {
  const base = { title: "Kho sáng", cadence: "daily", time: "07:00" };
  assert.deepEqual(scheduleBody(form({ ...base, cover_days: "7", as_of: "2026-01-01" }), { id: ID, role_key: "operations", status: "active" }).input,
    { cover_days: 7 });
  assert.deepEqual(scheduleBody(form({ ...base, formats: ["blog"], max_drafts: "1" }), { id: ID, role_key: "marketing", status: "active" }).input,
    { formats: ["blog"], max_drafts: 1 });
  assert.equal(scheduleBody(form({ ...base, slow_days: "1" }), { id: ID, role_key: "operations", status: "active" }), null);
});

test("NC-040-W3 marketing and operations reports render as text with their labels", () => {
  const m = reportView({ id: "r", kind: "marketing", actual_minor: 40, report: {
    business_name: XSS, summary: "Tóm tắt", products_used: ["Sản phẩm A"],
    drafts: [{ format: "blog", title: XSS, meta_description: "Mô tả", keywords: ["k1"], outline: ["Mở"], body: "Thân bài", hashtags: [] },
      { format: "social", title: "Bài", body: "Ngắn", hashtags: ["#a"] }] } });
  assert.equal(m.kind, "Marketing");
  assert.match(m.badge, /CHƯA ĐĂNG/);
  assert.equal(m.items.length, 2);
  assert.ok(m.items[0].label.includes(XSS) && m.items[0].detail.includes("Mô tả SEO: Mô tả"));
  const o = reportView({ id: "r", kind: "operations", actual_minor: 0, report: {
    as_of: "2026-11-30", params: { sales_days: 30 }, totals: { out_of_stock: 1, low_stock: 0, slow_moving: 1 }, unmatched_inventory_rows: 2,
    items: [{ kind: "out_of_stock", label: "Hàng A", on_hand: 0, warehouses: 1, units_sold: 6, suggested_quantity: 6, comment: "Đặt lại." },
      { kind: "slow_moving", label: "Hàng B", on_hand: 20, warehouses: 1, units_sold: 0, days_since_last_sale: null, stock_value_at_cost_minor: 200000, comment: "Xả hàng." }] } });
  assert.equal(o.kind, "Operations");
  assert.match(o.badge, /NỘI BỘ/);
  assert.ok(o.items[0].label.startsWith("[HẾT HÀNG]") && o.items[0].detail.includes("Gợi ý nhập thêm: 6"));
  assert.ok(o.items[1].detail.includes("Chưa bán trong kỳ xem xét") && o.items[1].detail.includes("200.000 đ"));
  assert.ok(o.notes.some((n) => n.includes("2 dòng tồn kho chưa khớp")));
  for (const row of [{ kind: "marketing", report: { drafts: "x" } }, { kind: "operations", report: null }]) {
    assert.deepEqual(reportView(row).items, []);
  }
});

import { test } from "node:test";
import assert from "node:assert/strict";
import { allowedPost } from "./app/lib/api.mjs";
import { OPS } from "./app/lib/cases.mjs";
import { SECTIONS, morningView } from "./app/lib/morning.mjs";
import { navGroups } from "./app/lib/nav.mjs";
import { amount, approveBody, caseList, orderList, pageView, reason } from "./app/lib/restock.mjs";

const id = (n) => `00000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
const form = (values) => { const f = new FormData(); for (const [k, v] of Object.entries(values)) f.set(k, v); return f; };
const line = (over = {}) => ({ product_id: id(1), code: "P1", label: "Mực", quantity: 10, free: 2, incoming: 0, sold_30: 29, min_level: 0, days_left: 2, unit_cost_minor: 100000, line_total_minor: 1000000, ...over });

test("NC-226-W1 the owner's form sends only products with a quantity", () => {
  assert.deepEqual(approveBody(form({ [`q_${id(1)}`]: "10", [`q_${id(2)}`]: "0", [`q_${id(3)}`]: "", [`q_${id(4)}`]: "2,5", note: " gấp " })),
    { lines: [{ product_id: id(1), quantity: 10 }, { product_id: id(4), quantity: 2.5 }], note: "gấp" });
  for (const bad of [{ [`q_${id(1)}`]: "0" }, { [`q_${id(1)}`]: "-1" }, { [`q_${id(1)}`]: "mười" }, { q_x: "1" }, { [`q_${id(1)}`]: "900000" }, {}]) assert.equal(approveBody(form(bad)), null);
  const [path, body, ok] = OPS.restock(form({ case_id: id(9), [`q_${id(1)}`]: "3" }));
  assert.ok(allowedPost(path));
  assert.deepEqual([path, body.lines.length, ok], [`/org/cases/${id(9)}/restock`, 1, "case_restocked"]);
  assert.equal(OPS.restock(form({ case_id: "x", [`q_${id(1)}`]: "3" })), null);
});

test("NC-226-W2 the list says why, and never hides products without a price", () => {
  const v = caseList({ kind: "suggested", supplier_name: null, lines: [line(), line({ product_id: "x" }), line({ days_left: null, min_level: 5, unit_cost_minor: null, line_total_minor: null })], total_minor: 1000000, unpriced: 1, debt_minor: 0 });
  assert.deepEqual([v.supplier, v.lines.length, v.debt, v.approved], ["Chưa rõ nhà cung cấp", 2, 0, false]);
  assert.match(v.total, /chưa gồm 1 mã/);
  assert.deepEqual(v.lines.map(reason), ["Còn đủ bán khoảng 2 ngày", "Dưới mức tối thiểu 5"]);
  assert.equal(amount(null, 0), "—");
  assert.equal(caseList(null), null);
});

test("NC-226-W3 the morning list is never ticked by itself and links to the Việc", () => {
  const none = { total: 0, items: [] };
  const v = morningView({ status: 200, body: { posts: none, accept: none, requests: none, subtasks: none, restock: { total: 1, items: [{ id: id(5), case_id: id(6), title: "Nhập hàng A: 1 mã sắp hết", total_minor: 1000000, unpriced: 0, checked: false, lines: [{ code: "P1", label: "Mực", quantity: 10, days_left: 2 }] }] } } });
  const [s] = v.sections;
  assert.deepEqual([s.kind, s.items[0].checked, s.items[0].href, s.items[0].works], ["restock", false, `/cases/${id(6)}`, ["P1 · Mực × 10 (còn 2 ngày bán)"]]);
  assert.ok(Object.hasOwn(SECTIONS, "restock"));
});

test("NC-226-W4 page data and menu", () => {
  assert.equal(pageView({ status: 403 }), null);
  const v = pageView({ status: 200, body: { has_stock: true, fresh: false, cases: [{ id: "x" }], suppliers: [{ ref: "-", name: null, count: 40, total_minor: 1, unpriced: 0, lines: [line()] }], on_the_way: [], owed: [], owed_total_minor: null } });
  assert.deepEqual([v.cases.length, v.suppliers[0].name, v.suppliers[0].count, v.owedTotal, v.fresh], [0, "Chưa rõ nhà cung cấp", 40, null, false]);
  const hrefs = (g) => g.flatMap((x) => x.items.map((i) => i.href));
  assert.ok(hrefs(navGroups("admin")).includes("/restock") && !hrefs(navGroups("operator")).includes("/restock"));
  assert.ok(!hrefs(navGroups("owner", false, "marketplace")).includes("/restock"));
});

test("NC-226-25 the person who orders sees goods, quantities and the owner's note, or nothing", () => {
  const id = "11111111-1111-4111-8111-111111111111";
  const v = orderList({ supplier_name: "Mực Việt", note: "Lấy hàng mới", lines: [{ product_id: id, code: "12A", label: "Hộp mực", quantity: 7 }] });
  assert.deepEqual([v.supplier, v.note, v.lines[0].code, v.lines[0].quantity], ["Mực Việt", "Lấy hàng mới", "12A", 7]);
  assert.equal(orderList(null), null);
  assert.equal(orderList({ lines: [] }), null);
});

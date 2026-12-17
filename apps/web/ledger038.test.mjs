import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { allowedPost } from "./app/lib/api.mjs";
import { OPS } from "./app/lib/ledger.mjs";
import { navGroups } from "./app/lib/nav.mjs";

const ID = "3e18aa97-3a6a-40eb-8343-0e7a1f2d6b23";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  return data;
}

test("NC-038-W1 ledger forms follow the API limits and build only allowed paths", () => {
  const ok = {
    plan: { code: "STD", name: " Gói chuẩn ", monthly_price_minor: "0" },
    customer: { name: "Thành Đức", client_org_id: ID, note: "" },
    subscription: { customer_id: ID, plan_id: ID, start_month: "2026-11" },
    "subscription-end": { id: ID, end_month: "2026-12" },
    invoice: { customer_id: ID, description: "Dịch vụ", amount_minor: "2000000", issue_date: "2026-11-01", due_date: "2026-11-08" },
    "invoices-from-subscriptions": { month: "2026-11", issue_date: "2026-11-01" },
    "invoice-issue": { id: ID },
    payment: { invoice_id: ID, amount_minor: "1", received_on: "2026-11-15", method: "bank", reference: "FT123" },
    expense: { category: "server", amount_minor: "400000", spent_on: "2026-11-03", description: "VPS" },
    "import-ai": { month: "2026-10" },
    capital: { kind: "contribution", amount_minor: "50000000", occurred_on: "2026-11-01", note: "" },
    void: { kind: "payments", id: ID, reason: "Trùng" },
  };
  for (const [op, values] of Object.entries(ok)) {
    const built = OPS[op](form(values));
    assert.ok(built, op);
    assert.ok(allowedPost(built[0]), built[0]);
  }
  assert.deepEqual(OPS.plan(form(ok.plan))[1], { code: "STD", name: "Gói chuẩn", monthly_price_minor: 0 });
  assert.equal(OPS.customer(form({ name: "Lẻ", client_org_id: "" }))[1].client_org_id, null);
  const bad = [
    ["plan", { code: "std", name: "x", monthly_price_minor: "1" }], ["plan", { code: "X", name: "x", monthly_price_minor: "-1" }],
    ["customer", { name: "x", client_org_id: "../../admin" }], ["invoice", { ...ok.invoice, due_date: "2026-10-01" }],
    ["invoice", { ...ok.invoice, amount_minor: "0" }], ["invoice", { ...ok.invoice, amount_minor: "1e9" }],
    ["payment", { ...ok.payment, method: "crypto" }], ["expense", { ...ok.expense, category: "salary" }],
    ["import-ai", { month: "2026-13" }], ["capital", { ...ok.capital, kind: "loan" }],
    ["void", { kind: "plans", id: ID, reason: "x" }], ["void", { kind: "invoices", id: ID, reason: "  " }],
    ["subscription", { ...ok.subscription, start_month: "11/2026" }],
  ];
  for (const [op, values] of bad) assert.equal(OPS[op](form(values)), null, `${op} ${JSON.stringify(values)}`);
  assert.ok(!allowedPost(`/org/ledger/plans/${ID}/void`));
  assert.ok(!allowedPost("/org/ledger/summary"));
});

test("NC-038-W2 ledger page: admin/owner only, owner-only forms, text only, says it records only", () => {
  const page = readFileSync("app/ledger/page.js", "utf8");
  assert.match(page, /if \(role !== "admin" && role !== "owner"\) \{/);
  assert.match(page, /const owner = role === "owner";/);
  assert.doesNotMatch(page, /dangerouslySetInnerHTML/);
  assert.match(page, /Chỉ ghi sổ/);
  // Outside the ONE organization the page discloses nothing about the feature (ADR-0004 D1).
  assert.doesNotMatch(page, /ONE_HOUSE_ORG_ID/);
  assert.match(page, /if \(r\.status === 404\) \{\n\s+return \(<main><Nav role=\{role\} ledger=\{me\.body\?\.ledger === true\} sales=\{me\.body\?\.sales_model\} \/><h1>Không tìm thấy<\/h1>/);
  const route = readFileSync("app/actions/ledger/route.js", "utf8");
  assert.match(route, /Object\.hasOwn\(OPS, op\)/);
  const hrefs = (role, ledger) => navGroups(role, ledger).flatMap((g) => g.items.map((i) => i.href));
  // The menu entry shows only in the ONE organization (/me says ledger: true) and only to admin/owner.
  // ONE-057: the ONE organization's lead funnel sits next to its ledger, behind the same flag.
  for (const href of ["/ledger", "/one-leads", "/einvoice"]) {
    assert.ok(hrefs("owner", true).includes(href) && hrefs("admin", true).includes(href), href);
    assert.ok(!hrefs("owner", false).includes(href) && !hrefs("operator", true).includes(href), href);
  }
  for (const file of ["app/ledger/page.js", "app/tasks/page.js", "app/costs/page.js"]) {
    assert.match(readFileSync(file, "utf8"), /<Nav role=\{[^}]+\} ledger=\{me\.body\?\.ledger === true\} sales=\{me\.body\?\.sales_model\} \/>/, file);
  }
});

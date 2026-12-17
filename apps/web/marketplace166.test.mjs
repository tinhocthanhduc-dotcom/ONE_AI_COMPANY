import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { HIDDEN_FOR_SALES_MODEL, navGroups } from "./app/lib/nav.mjs";
import { MARKETPLACE_TEMPLATES, marketplaceSource, marketplaceSourceId, profileDocument } from "./app/lib/forms.mjs";

const form = (entries) => { const f = new FormData(); for (const [k, v] of Object.entries(entries)) f.set(k, v); return f; };
const hrefs = (groups) => groups.flatMap((g) => g.items.map((i) => i.href));

test("ONE-166 marketplace sales model hides pages that need a sales app, contacts or debts", () => {
  const full = hrefs(navGroups("owner", false));
  const market = hrefs(navGroups("owner", false, "marketplace"));
  for (const href of HIDDEN_FOR_SALES_MODEL.marketplace) {
    assert.ok(full.includes(href), `${href} exists in the full menu`);
    assert.ok(!market.includes(href), `${href} hidden`);
  }
  for (const keep of ["/", "/orders", "/revenue", "/metrics", "/sources", "/profile", "/channel-board", "/tasks/new", "/approvals"]) {
    assert.ok(market.includes(keep), `${keep} kept`);
  }
  // Unknown or empty model: the full menu; no empty group is left behind.
  assert.deepEqual(hrefs(navGroups("owner", false, "other")), full);
  assert.ok(navGroups("owner", false, "marketplace").every((g) => g.items.length > 0));
});

test("ONE-166 every page passes the sales model to the menu", () => {
  for (const file of ["app/orders/page.js", "app/profile/page.js", "app/sources/page.js", "app/consents/page.js", "app/page.js"]) {
    const page = readFileSync(file, "utf8");
    for (const nav of page.match(/<Nav [^>]*\/>/g) || []) assert.match(nav, /sales=\{me\.body\?\.sales_model\}/, file);
  }
});

test("ONE-166 marketplace source form and reuse of an existing source", () => {
  assert.deepEqual(marketplaceSource(form({ template: "shopee_orders" })),
    { kind: "xlsx_upload", entity: "orders", name: "Đơn Shopee", source_ref: null, config: { template: "shopee_orders" } });
  assert.equal(marketplaceSource(form({ template: "tiktok_orders" })).name, "Đơn TikTok Shop");
  for (const bad of ["lazada", "", "shopee_orders "]) assert.equal(marketplaceSource(form({ template: bad })), null);
  const id = "0f6e2c1a-1111-4222-8333-944455556666";
  const list = [{ id: "x", kind: "xlsx_upload", config: { template: "shopee_orders" } },
    { id, kind: "xlsx_upload", status: "active", config: { template: "shopee_orders" } },
    { id: "0f6e2c1a-1111-4222-8333-944455550000", kind: "xlsx_upload", status: "active", config: {} }];
  assert.equal(marketplaceSourceId(list, "shopee_orders"), id);
  assert.equal(marketplaceSourceId(list, "tiktok_orders"), null);
  assert.equal(marketplaceSourceId(null, "shopee_orders"), null);
  assert.deepEqual(Object.keys(MARKETPLACE_TEMPLATES), ["shopee_orders", "tiktok_orders"]);
});

test("ONE-166 profile form keeps the sales model and refuses unknown values", () => {
  assert.equal(profileDocument(form({ name: "Shop", sales_model: "marketplace" })).sales_model, "marketplace");
  assert.equal(profileDocument(form({ name: "Shop" })).sales_model, "");
  assert.equal(profileDocument(form({ name: "Shop", sales_model: "retail" })), null);
});

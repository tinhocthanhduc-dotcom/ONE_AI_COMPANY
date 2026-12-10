import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { allowedPost } from "./app/lib/api.mjs";
import { OPS, backTo, createBody, day, kindOf, statusOf } from "./app/lib/contracts.mjs";

const ID = "3e18aa97-3a6a-40eb-8343-0e7a1f2d6b23";
const form = (o) => { const f = new FormData(); for (const [k, v] of Object.entries(o)) f.set(k, v); return f; };
const base = { kind: "sale", title: "Bán 10 máy in", value_minor: "50.000.000", starts_on: "2026-12-10" };

test("NC-096-01 create form: kinds, amounts, dates, schedule only for periodic kinds", () => {
  const sale = createBody(form({ ...base, item_title_0: "Giao đợt 1", item_kind_0: "delivery", item_due_0: "2026-12-20",
    item_title_1: "Thu cọc", item_kind_1: "payment", item_due_1: "2026-12-12", item_amount_1: "20.000.000", item_title_2: "" }));
  assert.equal(sale.value_minor, 50_000_000);
  assert.deepEqual(sale.items.map((i) => [i.kind, i.amount_minor]), [["delivery", 0], ["payment", 20_000_000]]);
  assert.equal(sale.schedule, undefined);
  const service = createBody(form({ ...base, kind: "service", every_months: "1", count: "12", item_title_0: "x" }));
  assert.deepEqual(service.schedule, { every_months: 1, count: 12 });
  assert.equal(service.items, undefined);
  for (const bad of [{ kind: "loan" }, { title: " " }, { value_minor: "1,5" }, { starts_on: "2026-02-30" },
    { ends_on: "2026-01-01" }, { kind: "rental", every_months: "13", count: "2" }, { kind: "rental", every_months: "1", count: "61" },
    { item_title_0: "x", item_kind_0: "evil", item_due_0: "2026-12-20" }, { item_title_0: "x", item_kind_0: "payment", item_due_0: "" },
    { customer_name: "a".repeat(201) }]) {
    assert.equal(createBody(form({ ...base, ...bad })), null, JSON.stringify(bad));
  }
});

test("NC-096-02 ops and paths: only contract endpoints, ids checked", () => {
  assert.deepEqual(OPS.status(form({ contract_id: ID, status: "done" })), [`/org/contracts/${ID}`, { status: "done" }, "contract_saved"]);
  assert.equal(OPS.status(form({ contract_id: "../x", status: "done" })), null);
  assert.equal(OPS.status(form({ contract_id: ID, status: "deleted" })), null);
  assert.deepEqual(OPS.done(form({ contract_id: ID, item_id: ID, done: "1" }))[1], { done: true });
  assert.equal(OPS.done(form({ contract_id: ID, item_id: ID, done: "yes" })), null);
  for (const p of ["/org/contracts", `/org/contracts/${ID}`, `/org/contracts/${ID}/items/${ID}/done`]) assert.ok(allowedPost(p), p);
  assert.ok(!allowedPost(`/org/contracts/${ID}/items`));
  assert.equal(backTo(form({ filter: "done" })), "/contracts?status=done");
  assert.equal(backTo(form({ filter: "https://evil" })), "/contracts");
  assert.equal(kindOf("framework"), "framework");
  assert.equal(kindOf("x"), null);
  assert.equal(statusOf("x"), "active");
  assert.equal(day("2026-12-10"), "10/12/2026");
});

test("NC-096-03 page: admin/owner only before any load, forms post to the contracts action, no raw HTML", () => {
  const page = readFileSync("app/contracts/page.js", "utf8");
  assert.ok(page.indexOf('if (role !== "admin" && role !== "owner")') < page.indexOf("load(`/org/contracts"));
  assert.doesNotMatch(page, /dangerouslySetInnerHTML/);
  assert.equal((page.match(/action="\/actions\/contracts"/g) || []).length, 3);
});

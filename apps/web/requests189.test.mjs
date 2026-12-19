import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { OPS, items, planView } from "./app/lib/requests.mjs";

const ID = "11111111-1111-4111-8111-111111111111";

function form(entries) {
  const f = new FormData();
  for (const [k, v] of Object.entries(entries)) f.append(k, v);
  return f;
}

test("NC-189-01 new request may leave the rows empty when the CEO agent proposes the split", () => {
  const base = { op: "create", title: "Tăng khách mới", result: "", due_on: "2026-12-30" };
  assert.deepEqual(OPS.create(form({ ...base, ceo_plan: "on" })),
    ["/org/requests", { title: "Tăng khách mới", result: "", due_on: "2026-12-30", items: [], ceo_plan: true }, "request_created_plan"]);
  assert.equal(OPS.create(form(base)), null); // no rows and no CEO: nothing to do
  assert.deepEqual(OPS.plan(form({ request_id: ID })), [`/org/requests/${ID}/plan`, {}, "request_plan"]);
  assert.equal(OPS.plan(form({ request_id: "../x" })), null);
  assert.match(readFileSync("app/lib/messages.js", "utf8"), /request_created_plan: "[^"]+",\n  request_plan: "/);
});

test("NC-189-02 a draft app brief only on a Marketing row; rows beyond five are read", () => {
  assert.deepEqual(items(form({ item_department_0: "marketing", item_title_0: "Chiến dịch", item_brief_0: "on" })),
    [{ department: "marketing", title: "Chiến dịch", app_brief: true }]);
  assert.equal(items(form({ item_department_0: "sales", item_title_0: "Gọi khách", item_brief_0: "on" })), null);
  const eight = Object.fromEntries(Array.from({ length: 8 }, (_, i) => [[`item_department_${i}`, "sales"], [`item_title_${i}`, `V${i}`]]).flat());
  assert.equal(items(form(eight)).length, 8);
});

test("NC-189-03 proposal view: working, failed, used, ready; bad rows dropped", () => {
  assert.equal(planView(null).state, "none");
  assert.equal(planView({ state: "running", items: [{ department: "sales", title: "x" }] }).state, "working");
  assert.equal(planView({ state: "failed", items: [] }).state, "failed");
  const ready = planView({ state: "done", rationale: "Vì sao", items: [
    { department: "sales", title: "Gọi khách", why: "Dễ chốt" },
    { department: "sales", title: "Gửi báo giá", why: "x", app_brief: true },
    { department: "Bad Dept", title: "x" }, { department: "sales", title: " " }, { department: "sales", title: "y", extra: 1 }] });
  assert.equal(ready.state, "ready");
  assert.deepEqual(ready.items, [{ department: "sales", title: "Gọi khách", why: "Dễ chốt", app_brief: false },
    { department: "sales", title: "Gửi báo giá", why: "x", app_brief: false }]);
  assert.deepEqual(planView({ state: "done", used: true, items: [{ department: "sales", title: "a" }] }).items, []);
  const page = readFileSync("app/requests/[id]/page.js", "utf8");
  assert.doesNotMatch(page, /dangerouslySetInnerHTML/);
  assert.match(page, /prefill=\{plan\.items\}/);
});

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { requestRows } from "./app/lib/command.mjs";
import { navGroups } from "./app/lib/nav.mjs";
import { OPS, backTo, items, progress, vnDay } from "./app/lib/requests.mjs";

const ID = "11111111-1111-4111-8111-111111111111";

function form(entries) {
  const f = new FormData();
  for (const [k, v] of Object.entries(entries)) f.append(k, v);
  return f;
}

test("NC-186-01 new request: rows with a title become items, a bad department refuses the form", () => {
  const f = form({ op: "create", title: " Tăng doanh thu ", result: "", due_on: "2026-12-30",
    item_department_0: "sales", item_title_0: "Tìm khách", item_department_1: "marketing", item_title_1: "",
    item_department_2: "finance", item_title_2: "Tính chi phí" });
  assert.deepEqual(OPS.create(f), ["/org/requests", { title: "Tăng doanh thu", result: "", due_on: "2026-12-30",
    items: [{ department: "sales", title: "Tìm khách" }, { department: "finance", title: "Tính chi phí" }] }, "request_created"]);
  assert.equal(items(form({ item_department_0: "Bad Dept", item_title_0: "x" })), null);
  assert.equal(OPS.create(form({ title: "x", due_on: "2026-12-30" })), null); // no item
  assert.equal(OPS.create(form({ title: "x", due_on: "30/12/2026", item_department_0: "sales", item_title_0: "y" })), null);
  assert.equal(OPS.create(form({ title: "x", due_on: "2026-12-30", item_department_0: "sales", item_title_0: "y".repeat(201) })), null);
});

test("NC-186-02 decide: redo needs a note and new items; accept/cancel send no items; ids checked", () => {
  assert.deepEqual(OPS.decide(form({ request_id: ID, verdict: "accept", note: "" })), [`/org/requests/${ID}/decide`, { verdict: "accept", note: "" }, "request_accept"]);
  assert.equal(OPS.decide(form({ request_id: ID, verdict: "redo", note: "" , item_department_0: "sales", item_title_0: "x" })), null);
  assert.equal(OPS.decide(form({ request_id: ID, verdict: "redo", note: "thiếu" })), null);
  const redo = OPS.decide(form({ request_id: ID, verdict: "redo", note: "thiếu", item_department_0: "sales", item_title_0: "Bổ sung" }));
  assert.deepEqual(redo[1], { verdict: "redo", note: "thiếu", items: [{ department: "sales", title: "Bổ sung" }] });
  assert.equal(OPS.decide(form({ request_id: "x", verdict: "accept" })), null);
  assert.equal(OPS.decide(form({ request_id: ID, verdict: "delete" })), null);
  assert.equal(OPS.add(form({ request_id: ID, item_department_0: "sales", item_title_0: "x" }))[0], `/org/requests/${ID}/items`);
  assert.equal(backTo(form({ request_id: ID })), `/requests/${ID}`);
  assert.equal(backTo(form({ request_id: "../x" })), "/requests");
});

test("NC-186-03 progress, days, home rows and menu", () => {
  assert.deepEqual(progress({ items: 3, items_done: 2, items_overdue: 1, percent: 66 }), { line: "Xong 2/3 việc · 1 quá hạn", percent: 66, overdue: true });
  assert.deepEqual(progress(null), { line: "Xong 0/0 việc", percent: null, overdue: false });
  assert.equal(vnDay("2026-12-30"), "30/12/2026");
  assert.equal(vnDay("x"), "");
  assert.deepEqual(requestRows({ requests_review: { total: 2, items: [{ id: ID, title: "A" }, { id: "bad", title: "B" }] } }),
    { total: 2, rows: [{ id: ID, title: "A" }] });
  assert.deepEqual(requestRows({}), { total: 0, rows: [] });
  const hrefs = (role) => navGroups(role).flatMap((g) => g.items.map((i) => i.href));
  assert.ok(hrefs("owner").includes("/requests"));
  assert.ok(!hrefs("operator").includes("/requests"));
  const page = readFileSync("app/requests/[id]/page.js", "utf8");
  assert.doesNotMatch(page, /dangerouslySetInnerHTML/);
  assert.match(readFileSync("app/actions/requests/route.js", "utf8"), /formAction/);
});

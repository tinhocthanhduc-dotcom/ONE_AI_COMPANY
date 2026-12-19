import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { department, view } from "./app/lib/cases.mjs";
import { commandCenter, departmentRows, doneLine, goalView, needRows, stateTiles } from "./app/lib/command.mjs";

const BODY = {
  cases: { open: 7, doing: 2, unassigned: 1, waiting: 1, accept: 2, exception: 1, overdue: 2, done_month: 1, percent: 12 },
  departments: [
    { key: "sales", name: "Bán hàng", open: 4, overdue: 1, done_month: 1, exception: 0, percent: 20 },
    { key: "Bad Key", name: "x", open: 1 },
    { key: "finance", name: "<b>Tài chính</b>", open: 2, overdue: 1, done_month: 0, exception: 1, percent: 0 },
  ],
  needs_you: [
    { id: "11111111-1111-4111-8111-111111111111", title: "Thu nợ kẹt", state: "exception", department_name: "Tài chính", step_title: "Gọi khách", overdue: true },
    { id: "not-a-uuid", title: "x", state: "exception" },
    { id: "22222222-2222-4222-8222-222222222222", title: "Nghiệm thu", state: "accept", overdue: false },
    { id: "33333333-3333-4333-8333-333333333333", title: "lạ", state: "doing" },
  ],
  goals: { month: "2026-12", revenue: { actual_minor: 3000000, target_minor: 10000000, percent: 30, projected_minor: 5000000, status: "behind" },
    kpi_status: { on_track: 3, behind: 2 }, behind: [{ key: "sales.revenue", title: "Doanh thu", department_name: "Bán hàng" }],
    receivables_overdue_minor: 4000000 },
};

test("NC-185-01 tiles: one per state, link to its list, tone only when there is something", () => {
  const tiles = stateTiles(BODY);
  assert.deepEqual(tiles.map((t) => [t.key, t.value, t.href]), [
    ["exception", 1, "/cases?view=exceptions"], ["overdue", 2, "/cases?view=overdue"], ["accept", 2, "/cases?view=accept"],
    ["unassigned", 1, "/cases?view=unassigned"], ["doing", 2, "/cases?view=doing"], ["waiting", 1, "/cases?view=waiting"]]);
  assert.equal(tiles[0].tone, "danger");
  assert.equal(stateTiles({ cases: { exception: 0 } })[0].tone, "");
  assert.equal(stateTiles({ cases: { exception: "3" } })[0].value, null);
  assert.equal(doneLine(BODY), "Đang mở 7 việc · xong 1 việc tháng này (12% số việc)");
  assert.equal(doneLine({ cases: {} }), "");
  assert.equal(commandCenter({ status: 403, body: { cases: {} } }), null);
  assert.equal(commandCenter({ status: 200, body: { detail: "x" } }), null);
});

test("NC-185-02 departments and needs: bad keys and ids dropped, text only, links filtered", () => {
  const d = departmentRows(BODY);
  assert.deepEqual(d.map((r) => r.key), ["sales", "finance"]);
  assert.equal(d[0].href, "/cases?view=open&department=sales");
  assert.equal(typeof d[1].name, "string");
  const n = needRows(BODY);
  assert.deepEqual(n.map((r) => [r.title, r.state, r.danger]), [["Thu nợ kẹt", "Chờ chủ xử lý", true], ["Nghiệm thu", "Chờ anh/chị nghiệm thu", false]]);
  assert.equal(n[0].meta, "Tài chính · Gọi khách");
});

test("NC-185-03 goal: revenue against the owner's goal, no goal says so", () => {
  const g = goalView(BODY);
  assert.equal(g.percent, 30);
  assert.equal(g.hasGoal, true);
  assert.equal(g.behindGoal, true);
  assert.equal(g.behindCount, 2);
  assert.match(g.revenue, /3\.000\.000/);
  assert.equal(g.hasDebt, true);
  const none = goalView({ goals: { revenue: { actual_minor: 0, target_minor: null, percent: null } } });
  assert.equal(none.hasGoal, false);
  assert.equal(none.percent, null);
  assert.equal(goalView({}), null);
});

test("NC-185-04 Việc list accepts the new views and a department; home page reads the command center for admins", () => {
  for (const v of ["accept", "unassigned", "doing", "waiting", "done_month", "overdue"]) assert.equal(view(v), v);
  assert.equal(view("__proto__"), "open");
  assert.equal(department("sales"), "sales");
  assert.equal(department("sales&x=1"), "");
  assert.equal(department(["sales"]), "");
  const page = readFileSync("app/page.js", "utf8");
  assert.match(page, /admin \? load\("\/org\/command-center"\) : Promise\.resolve\(null\)/);
  assert.doesNotMatch(page, /dangerouslySetInnerHTML/);
  const cases = readFileSync("app/cases/page.js", "utf8");
  assert.match(cases, /&department=\$\{dept\}/);
});

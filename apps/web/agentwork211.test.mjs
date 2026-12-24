// ONE-211: agents do a Việc and another agent checks it: form flag, proposal view, case line, report view.
import assert from "node:assert/strict";
import { test } from "node:test";
import { agentWork } from "./app/lib/cases.mjs";
import { reportView } from "./app/lib/report.mjs";
import { items, planView } from "./app/lib/requests.mjs";

const ID = "11111111-1111-4111-8111-111111111111";
function form(values) {
  const f = new FormData();
  for (const [k, v] of Object.entries(values)) f.set(k, v);
  return f;
}

test("NC-211-W1 the AI tick is sent only when ticked and never with an app brief", () => {
  const row = { item_department_0: "marketing", item_title_0: "Soạn bài" };
  assert.deepEqual(items(form(row)), [{ department: "marketing", title: "Soạn bài" }]);
  assert.deepEqual(items(form({ ...row, item_ai_0: "on" })), [{ department: "marketing", title: "Soạn bài", ai: true }]);
  assert.equal(items(form({ ...row, item_ai_0: "on", item_brief_0: "on" })), null);
});

test("NC-211-W2 a proposal keeps items marked for AI", () => {
  const plan = planView({ state: "done", items: [{ department: "sales", title: "A", why: "b", app_brief: false, ai: true },
    { department: "sales", title: "B", why: "b", app_brief: false, ai: false }] });
  assert.equal(plan.state, "ready");
  assert.deepEqual(plan.items.map((i) => i.ai === true), [true, false]);
});

test("NC-211-W3 case line: known states only, reason only when it went to the owner", () => {
  assert.equal(agentWork(null), null);
  assert.equal(agentWork({ status: "constructor" }), null);
  const back = agentWork({ status: "to_owner", round: 2, role: "sales", checker: "auditor", reason: "Hết ngân sách AI", task_id: ID });
  assert.match(back.line, /giao lại cho chủ \(lần 2\)/);
  assert.equal(back.reason, "Hết ngân sách AI");
  assert.equal(back.task, ID);
  assert.equal(agentWork({ status: "working", round: 1, reason: "x", task_id: "../x" }).task, null);
  assert.equal(agentWork({ status: "working", round: 1, reason: "x" }).reason, "");
});

test("NC-211-W4 the check report shows its verdict in words", () => {
  const view = reportView({ id: ID, kind: "work_check", report: { verdict: "redo", summary: "Mới có một bài.", feedback: "Thêm bài", round: 1 } });
  assert.equal(view.title, "Chưa đạt, cần sửa");
  assert.deepEqual(view.notes, ["Cần sửa: Thêm bài"]);
});

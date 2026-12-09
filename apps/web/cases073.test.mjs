import { test } from "node:test";
import assert from "node:assert/strict";
import { allowedPost } from "./app/lib/api.mjs";
import { OPS, assignee, backTo, view } from "./app/lib/cases.mjs";

const ID = "11111111-2222-4333-8444-555555555555";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  return data;
}

test("NC-073-W1 case forms", () => {
  assert.deepEqual(OPS.create(form({ title: " Gọi lại khách ", department: "sales", assignee: `user:${ID}`, note: "", due_at: "2026-12-10T17:00" })),
    ["/org/cases", { process: "manual", title: "Gọi lại khách", department: "sales", note: "", assignee: { type: "user", id: ID }, due_at: "2026-12-10T17:00:00+07:00" }, "case_created"]);
  assert.deepEqual(OPS.create(form({ title: "x", department: "owner", assignee: "" }))[1], { process: "manual", title: "x", department: "owner", note: "" });
  for (const bad of [{ title: "" }, { department: "Sales!" }, { assignee: "user:x" }, { assignee: `robot:${ID}` }, { due_at: "mai" }, { note: "x".repeat(1001) }]) {
    assert.equal(OPS.create(form({ title: "ok", department: "owner", ...bad })), null, JSON.stringify(bad));
  }
  assert.deepEqual(OPS.advance(form({ case_id: ID, to_step: "done", outcome: "completed", note: "" })),
    [`/org/cases/${ID}/advance`, { to_step: "done", note: "", outcome: "completed" }, "case_moved"]);
  assert.equal(OPS.advance(form({ case_id: ID, to_step: "check", outcome: "completed" })), null);
  assert.equal(OPS.advance(form({ case_id: ID, to_step: "../x" })), null);
  assert.equal(OPS.advance(form({ case_id: ID, to_step: "done", outcome: "made_up" })), null);
  assert.equal(OPS.note(form({ case_id: ID, note: " " })), null);
  assert.deepEqual(OPS.assign(form({ case_id: ID, assignee: "" })), [`/org/cases/${ID}/assign`, { assignee: null }, "case_assigned"]);
  assert.equal(OPS.cancel(form({ case_id: "x" })), null);
  assert.equal(assignee(`agent:${ID}:x`), undefined);
  assert.equal(backTo(form({ case_id: ID })), `/cases/${ID}`);
  assert.equal(backTo(form({ case_id: "../../x" })), "/cases");
  assert.equal(view("exceptions"), "exceptions");
  assert.equal(view("__proto__"), "open");
  for (const path of ["/org/cases", `/org/cases/${ID}/advance`, `/org/cases/${ID}/note`, `/org/cases/${ID}/assign`, `/org/cases/${ID}/cancel`]) {
    assert.ok(allowedPost(path), path);
  }
  assert.ok(!allowedPost(`/org/cases/${ID}/delete`));
});

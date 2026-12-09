import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { taskInput } from "./app/lib/forms.mjs";
import { scheduleSpec } from "./app/lib/schedform.mjs";
import { scheduleBody } from "./app/lib/schedule.mjs";
import { agentSpecs } from "./app/lib/taskform.mjs";

const form = (values) => {
  const f = new FormData();
  for (const [k, v] of Object.entries(values)) f.append(k, v);
  return f;
};
const CEO = { id: "0b92a139-1111-4111-8111-111111111111", role_key: "ceo", status: "active" };

test("NC-083-W1 CEO: brief summary or goal, never both; anything else falls back to the goal", () => {
  assert.deepEqual(taskInput("ceo", form({ brief: "morning", goal: "Thu nợ" })), { brief: "morning" });
  assert.deepEqual(taskInput("ceo", form({ brief: "evening" })), { brief: "evening" });
  assert.deepEqual(taskInput("ceo", form({ brief: "", goal: "Thu nợ" })), { goal: "Thu nợ" });
  assert.equal(taskInput("ceo", form({ brief: "noon" })), null);
  const spec = agentSpecs("2026-12-09").ceo;
  assert.equal(spec.fields[0].name, "brief");
  assert.deepEqual(spec.templates[0].values, { brief: "morning" });
  const sched = scheduleSpec("ceo", "2026-12-09");
  const body = scheduleBody(form({ title: sched.preset.title, cadence: "daily", time: "08:00", brief: "morning" }), CEO);
  assert.deepEqual(body.input, { brief: "morning" });
});

test("NC-083-W2 brief page shows the CEO summary as AI text; approvals lists owner exceptions for admin+", () => {
  const page = readFileSync("app/brief/page.js", "utf8");
  assert.match(page, /data\.body\?\.summary/);
  assert.match(page, /AI\) viết/);
  assert.doesNotMatch(page, /dangerouslySetInnerHTML/);
  const approvals = readFileSync("app/approvals/page.js", "utf8");
  assert.match(approvals, /\["admin", "owner"\]\.includes\(me\.body\?\.role\) \? await load\("\/org\/cases\?view=exceptions"\)/);
  assert.match(approvals, /href=\{`\/cases\/\$\{c\.id\}`\}/);
  assert.match(approvals, /filter\(\(c\) => isUuid\(c\?\.id\)\)/);
});

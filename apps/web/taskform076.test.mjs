import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { ROLE_LABELS, taskInput } from "./app/lib/forms.mjs";
import { AGENT_ORDER, agentSpecs, formValues, ranges, tplParam } from "./app/lib/taskform.mjs";

// What the browser sends for step 2 with these values (selects send their first option when unset).
function submit(spec, values) {
  const form = new FormData();
  for (const f of spec.fields) {
    if (f.type === "formats") for (const k of Array.isArray(values.formats) ? values.formats : Object.keys(f.options)) form.append("formats", k);
    else if (f.type === "select") form.append(f.name, values[f.name] || Object.keys(f.options)[0]);
    else form.append(f.name, values[f.name] ?? "");
  }
  return form;
}

test("NC-076-01 every agent role has a step-2 spec, and only those", () => {
  const specs = agentSpecs("2026-12-09");
  assert.deepEqual(Object.keys(specs).sort(), Object.keys(ROLE_LABELS).sort());
  assert.deepEqual([...AGENT_ORDER].sort(), Object.keys(ROLE_LABELS).sort());
});

test("NC-076-02 the empty form and every template are accepted by taskInput (same rules as before)", () => {
  const specs = agentSpecs("2026-12-09");
  for (const [role, spec] of Object.entries(specs)) {
    const blank = formValues(spec, null);
    const needsText = spec.fields.some((f) => ["question", "goal"].includes(f.name)) && role !== "finance";
    if (!needsText) assert.notEqual(taskInput(role, submit(spec, blank.values)), null, `${role} blank`);
    spec.templates.forEach((t, i) => {
      const v = formValues(spec, i);
      assert.equal(v.title, t.label);
      assert.notEqual(taskInput(role, submit(spec, v.values)), null, `${role} template ${i}`);
    });
  }
});

test("NC-076-03 date ranges in Vietnam calendar; template index parsing", () => {
  assert.deepEqual(ranges("2026-12-09"), { week: { from: "2026-11-30", to: "2026-12-06" }, month: { from: "2026-11-01", to: "2026-11-30" }, last7: { from: "2026-12-03", to: "2026-12-09" } });
  assert.deepEqual(ranges("2026-03-01").month, { from: "2026-02-01", to: "2026-02-28" });
  assert.deepEqual(ranges("2026-12-07").week, { from: "2026-11-30", to: "2026-12-06" }); // a Monday
  assert.equal(tplParam("1"), 1);
  for (const bad of [undefined, "", "-1", "1e3", "abc", "123", ["1"]]) assert.equal(tplParam(bad), null);
  const spec = agentSpecs("2026-12-09").sales;
  assert.deepEqual(formValues(spec, 99), { title: "", values: {} });
});

test("NC-076-04 page and action: agent id only as a checked UUID, form posts to the same action", () => {
  const page = readFileSync("app/tasks/new/page.js", "utf8");
  assert.match(page, /const chosen = isUuid\(agentParam\) \? rows\.find\(\(a\) => a\.id === agentParam\) : null;/);
  assert.match(page, /<form method="post" action="\/actions\/task-create"/);
  assert.match(page, /name="key" value=\{randomUUID\(\)\}/);
  assert.doesNotMatch(page, /dangerouslySetInnerHTML/);
  const route = readFileSync("app/actions/task-create/route.js", "utf8");
  assert.match(route, /const back = agentId \? `\/tasks\/new\?agent=\$\{agentId\}` : "\/tasks\/new";/);
});

test("NC-077-03 viewer gets no task form (POST /org/tasks is operator+)", () => {
  const page = readFileSync("app/tasks/new/page.js", "utf8");
  assert.match(page, /const canGive = role === "operator" \|\| role === "admin" \|\| role === "owner";/);
  // The viewer branch must exist, return early (before agents load), and render no form.
  const guard = page.indexOf("if (!canGive) {");
  const agents = page.indexOf('load("/org/agents")');
  assert.ok(guard > 0 && agents > guard, "guard before agents load");
  const branch = page.slice(guard, agents);
  assert.match(branch, /return \(/);
  assert.match(branch, /chỉ có quyền xem/);
  assert.doesNotMatch(branch, /<form|formAction|\/actions\//);
});

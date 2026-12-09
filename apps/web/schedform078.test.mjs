import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { ROLE_LABELS } from "./app/lib/forms.mjs";
import { scheduleSpec } from "./app/lib/schedform.mjs";
import { scheduleBody } from "./app/lib/schedule.mjs";

const AGENT = (role) => ({ id: "0b92a139-1111-4111-8111-111111111111", role_key: role, status: "active" });

function submit(spec, p) {
  const form = new FormData();
  form.append("title", p?.title || "Lịch thử");
  form.append("cadence", p?.cadence || "daily");
  form.append("weekday", p?.weekday || "1");
  form.append("month_day", p?.month_day || "1");
  form.append("time", p?.time || "08:00");
  const values = p?.values || {};
  for (const f of spec.fields) {
    if (f.type === "formats") for (const k of Object.keys(f.options)) form.append("formats", k);
    else if (f.type === "select") form.append(f.name, values[f.name] || Object.keys(f.options)[0]);
    else form.append(f.name, values[f.name] ?? "");
  }
  return form;
}

test("NC-078-01 schedule step 2: no scheduler-filled dates, Finance/Auditor pick a period", () => {
  for (const role of Object.keys(ROLE_LABELS)) {
    const spec = scheduleSpec(role, "2026-12-09");
    const names = spec.fields.map((f) => f.name);
    assert.ok(!names.includes("as_of") && !names.includes("from") && !names.includes("to"), role);
    if (role === "finance" || role === "auditor") assert.equal(names[0], "period");
  }
  assert.equal(scheduleSpec("nope"), null);
});

test("NC-078-02 every suggested schedule and every blank form is accepted by scheduleBody", () => {
  for (const role of Object.keys(ROLE_LABELS)) {
    const spec = scheduleSpec(role, "2026-12-09");
    if (spec.preset) assert.notEqual(scheduleBody(submit(spec, spec.preset), AGENT(role)), null, `${role} preset`);
    if (role !== "research" && role !== "ceo") assert.notEqual(scheduleBody(submit(spec, null), AGENT(role)), null, `${role} blank`);
  }
});

test("NC-078-03 schedules page posts to the same actions; agent id only as a checked UUID", () => {
  const page = readFileSync("app/schedules/page.js", "utf8");
  assert.match(page, /const chosen = isUuid\(agentParam\) \? agents\.find\(\(a\) => a\.id === agentParam\) : null;/);
  assert.match(page, /<form method="post" action="\/actions\/schedule-create" className="stack">/);
  assert.match(page, /<input type="hidden" name="preset" value="ai-cost-reminder" \/>/);
  assert.doesNotMatch(page, /dangerouslySetInnerHTML|style=\{\{/);
});

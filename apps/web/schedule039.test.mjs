import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { allowedPost } from "./app/lib/api.mjs";
import { AI_COST_REMINDER, clock, scheduleBody } from "./app/lib/schedule.mjs";
import { navGroups } from "./app/lib/nav.mjs";

const ID = "3e18aa97-3a6a-40eb-8343-0e7a1f2d6b23";
const agent = (role_key, status = "active") => ({ id: ID, role_key, status });

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  return data;
}

test("NC-039-W1 schedule forms build the API body per agent role", () => {
  const base = { title: " Báo cáo sáng ", cadence: "daily", time: "08:00" };
  assert.deepEqual(scheduleBody(form({ ...base, period: "yesterday" }), agent("finance")),
    { kind: "agent", agent_id: ID, title: "Báo cáo sáng", cadence: "daily", hour: 8, minute: 0, period: "yesterday", input: {} });
  assert.deepEqual(scheduleBody(form({ ...base, cadence: "weekly", weekday: "1", time: "07:30", lead_days: "7", offer: "" }), agent("sales")),
    { kind: "agent", agent_id: ID, title: "Báo cáo sáng", cadence: "weekly", weekday: 1, hour: 7, minute: 30, input: { lead_days: 7 } });
  assert.deepEqual(scheduleBody(form({ ...base, cadence: "monthly", month_day: "1", question: "Giá mực?" }), agent("research")).input,
    { question: "Giá mực?" });
  const bad = [
    [{ ...base }, agent("finance")], // no period
    [{ ...base, period: "last_year" }, agent("auditor")],
    [{ ...base, cadence: "monthly", month_day: "31", period: "yesterday" }, agent("finance")],
    [{ ...base, time: "24:00", period: "yesterday" }, agent("finance")],
    [{ ...base, question: "" }, agent("research")],
    [{ ...base, lead_days: "99" }, agent("sales")],
    [{ ...base, period: "yesterday" }, agent("finance", "suspended")],
    [{ ...base }, agent("test")],
    [{ ...base, title: "" , period: "yesterday" }, agent("finance")],
  ];
  for (const [values, a] of bad) assert.equal(scheduleBody(form(values), a), null, JSON.stringify(values));
  assert.deepEqual(clock("23:59"), [23, 59]);
  assert.equal(clock("8:00"), null);
});

test("NC-039-W2 only the schedule endpoints are added; the reminder is fixed and internal", () => {
  assert.ok(allowedPost("/org/schedules"));
  assert.ok(allowedPost(`/org/schedules/${ID}/status`));
  for (const path of ["/org/schedules/run", `/org/schedules/${ID}`, `/org/schedules/${ID}/status/x`, "/org/schedules?x=1"]) {
    assert.equal(allowedPost(path), false, path);
  }
  assert.deepEqual(AI_COST_REMINDER, { kind: "reminder", title: "Nhập chi phí AI tháng {prev_month} vào sổ cái ONE",
    cadence: "monthly", month_day: 1, hour: 8, minute: 0 });
  const page = readFileSync(new URL("./app/schedules/page.js", import.meta.url), "utf8");
  assert.match(page, /me\.body\?\.ledger === true/); // the reminder button only in the ONE organization
  const hrefs = (role) => navGroups(role).flatMap((g) => g.items.map((i) => i.href));
  assert.ok(hrefs("admin").includes("/schedules") && !hrefs("operator").includes("/schedules"));
});

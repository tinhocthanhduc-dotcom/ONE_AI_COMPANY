// ONE-212: the AI team page view.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { navGroups } from "./app/lib/nav.mjs";
import { teamView } from "./app/lib/team.mjs";

const ID = "11111111-1111-4111-8111-111111111111";
const ID2 = "22222222-2222-4222-8222-222222222222";

test("NC-212-W1 lines link to the Việc, else the task, and never to anything else", () => {
  const v = teamView({ agents: [], done: { total: 3, items: [
    { title: "A", role: "sales", case_id: ID, task_id: ID2, note: "x" }, { title: "B", role: "sales", case_id: null, task_id: ID2 },
    { title: "C", role: "sales", case_id: "../x", task_id: 5 }] } });
  assert.deepEqual(v.done.items.map((i) => i.href), [`/cases/${ID}`, `/tasks/${ID2}`, null]);
  assert.equal(v.done.items[0].role, "Bán hàng");
  assert.equal(v.done.total, 3);
});

test("NC-212-W2 agents, what waits and unknown values", () => {
  const v = teamView({ agents: [{ id: ID, role: "finance", state: "running", now: "Xem công nợ", runs_today: 2, last_at: null },
    { id: ID2, role: "constructor", state: "toString", runs_today: -1 }, { id: "x" }],
  doing: { total: 2, items: [{ title: "A", note: "running" }, { title: "B", note: "queued" }] },
  decide: [{ key: "drafts", count: 2 }, { key: "constructor", count: 9 }, { key: "approvals", count: 0 }],
  stuck: { total: 0, items: [], no_budget: ["finance"] } });
  assert.deepEqual(v.agents.map((a) => [a.role, a.label, a.runs]), [["Tài chính", "Đang làm", 2], ["constructor", "Rảnh", 0]]);
  assert.deepEqual(v.doing.items.map((i) => i.note), ["đang làm", "chờ tới lượt"]);
  assert.deepEqual(v.decide.map((d) => [d.key, d.count, d.href]), [["drafts", 2, "/ai-staff"]]);
  assert.deepEqual(v.stuck.noBudget, ["Tài chính"]);
  assert.equal(teamView(null), null);
  assert.deepEqual(teamView({}).feed, []);
});

test("NC-212-W3 menu: admin and owner; the page changes nothing", () => {
  const links = (role) => navGroups(role).flatMap((g) => g.items.map((i) => i.href));
  assert.ok(links("owner").includes("/team") && links("admin").includes("/team"));
  assert.ok(!links("operator").includes("/team") && !links("viewer").includes("/team"));
  assert.doesNotMatch(readFileSync("app/team/page.js", "utf8"), /<form|fetch\(/);
});

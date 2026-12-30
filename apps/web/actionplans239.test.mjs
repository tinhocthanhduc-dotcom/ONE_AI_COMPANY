import { test } from "node:test";
import assert from "node:assert/strict";
import { decideRequest, planTitle, plansView } from "./app/lib/actionplans.mjs";
import { allowedPost } from "./app/lib/api.mjs";
import { daysLate, nextStep, tabOf } from "./app/lib/contentplanview.mjs";
import { morningView } from "./app/lib/morning.mjs";

const id = (n) => `00000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
const form = (o, items = []) => { const f = new FormData(); Object.entries(o).forEach(([k, v]) => f.set(k, v)); items.forEach((i) => f.append("item", i)); return f; };
const plan = (over = {}) => ({ id: id(1), kind: "month", period_start: "2027-01-01", expires_on: "2027-01-07", items: [], targets: [], ...over });

test("NC-239-W1 a plan shows its lines by channel, the ones past their day apart, and people's targets", () => {
  const [p] = plansView({ status: 200, body: { pending: [plan({
    items: [{ id: id(2), planned_on: "2027-01-01", channel: "video", topic: "Cũ" }, { id: id(3), planned_on: "2027-01-05", channel: "wordpress", topic: "Bài A" }, { id: "x", channel: "video" }],
    targets: [{ name: "An", title: "Doanh thu bán", unit: "vnd", target: 6250000 }],
  })], recent: [] } }, "2027-01-02").pending;
  assert.equal(p.title, "Kế hoạch tháng 01/2027");
  assert.deepEqual(p.channels.map((c) => [c.label, c.items.map((i) => [i.day, i.past])]), [["Website", [["05/01", false]]], ["Video ngắn", [["01/01", true]]]]);
  assert.deepEqual([p.total, p.until, p.lastDay, p.late], [2, "07/01", false, false]);
  assert.match(p.targets[0].amount, /6\.250\.000/);
  assert.equal(planTitle({ kind: "topup", period_start: "2026-12-21" }), "Giao bù tuần 21/12");
});

test("NC-239-W2 answered plans say what went to the apps; a failed load shows nothing", () => {
  const { recent } = plansView({ status: 200, body: { pending: [], recent: [
    plan({ status: "approved", handed: 12, dropped: 3, with_targets: true }), plan({ id: id(4), status: "expired", handed: 0, dropped: 9 })] } }, "2027-01-09");
  assert.deepEqual(recent.map((r) => [r.status, r.detail]), [["Đã duyệt", "giao app 12 mục, bỏ 3 mục, có chỉ tiêu nhân viên"], ["Quá hạn, đã bỏ", "không giao app việc nào"]]);
  assert.equal(plansView({ status: 403 }, "2027-01-09"), null);
});

test("NC-243-W3 the empty page only says ONE no longer plans when the switch is known to be off", () => {
  const off = (body) => plansView({ status: 200, body: { pending: [], recent: [], ...body } }, "2027-01-09").autoOff;
  assert.deepEqual([off({ auto_plan: false }), off({ auto_plan: true }), off({}), off({ auto_plan: "false" })], [true, false, false, false]);
});

test("NC-239-W3 the form approves only ticked lines; refusing sends no line; nothing ticked is asked again", () => {
  const { plan: pid, body } = decideRequest(form({ plan_id: id(1), decision: "approve" }, [id(2), id(3)]));
  assert.ok(allowedPost(`/org/action-plans/${pid}/decide`));
  assert.deepEqual(body, { decision: "approve", items: [id(2), id(3)], targets: false });
  assert.deepEqual(decideRequest(form({ plan_id: id(1), decision: "reject", targets: "1" }, [id(2)])).body, { decision: "reject" });
  assert.deepEqual(decideRequest(form({ plan_id: id(1), decision: "approve", targets: "1" })).body, { decision: "approve", items: [], targets: true });
  assert.equal(decideRequest(form({ plan_id: id(1), decision: "approve" })).error, "plan_pick");
  assert.equal(decideRequest(form({ plan_id: id(1), decision: "approve" }, [id(2), id(2)])).error, "input");
  assert.equal(decideRequest(form({ plan_id: "1", decision: "approve" }, [id(2)])).error, "input");
  assert.equal(decideRequest(form({ plan_id: id(1) }, [id(2)])).error, "input");
});

test("NC-239-W4 a proposed line in the calendar is never late and points to the plan; the morning page counts plans", () => {
  const item = { state: "proposed", status: "proposed", planned_on: "2027-01-01" };
  assert.equal(daysLate(item, "2027-01-05"), 0);
  assert.equal(tabOf(item, "2027-01-05"), "sap-dang");
  assert.equal(nextStep(item, "2027-01-05").href, "/action-plans");
  assert.equal(morningView({ status: 200, body: { plans: 2 } }).plans, 2);
});

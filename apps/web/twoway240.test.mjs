import { test } from "node:test";
import assert from "node:assert/strict";
import { plansView } from "./app/lib/actionplans.mjs";
import { REASONS } from "./app/lib/sendswitches.mjs";
import { ZALO_STATE, autoSent } from "./app/lib/aistaff.mjs";

const id = (n) => `00000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
const plan = (over = {}) => ({ id: id(1), kind: "month", period_start: "2027-01-01", expires_on: "2027-01-07", items: [], targets: [], ...over });

test("NC-240-W1 a line the app would drop says why; the others carry no warning", () => {
  const items = ["busy", "off", null, "constructor"].map((clash, n) => ({ id: id(n + 2), planned_on: "2027-01-05", channel: "wordpress", topic: "Bài", clash }));
  const got = plansView({ status: 200, body: { pending: [plan({ items })], recent: [] } }, "2027-01-02").pending[0].channels[0].items.map((i) => i.clash);
  assert.match(got[0], /App đã tự xếp bài/);
  assert.match(got[1], /tắt nhận/);
  assert.equal(got[2], null);
  assert.equal(got[3], null);
});

test("NC-240-W2 an approved plan says how many lines the app did not do, and why", () => {
  const detail = (app_dropped) => plansView({ status: 200, body: { pending: [], recent: [plan({ status: "approved", handed: 8, dropped: 1, app_dropped })] } }, "2027-01-09").recent[0].detail;
  assert.equal(detail({ app_taken: 3, other: 1 }), "giao app 8 mục, bỏ 1 mục, app không làm 4 mục (3 lịch app đã đủ bài, 1 chưa rõ lý do)");
  assert.equal(detail({}), "giao app 8 mục, bỏ 1 mục");
  assert.equal(detail(undefined), "giao app 8 mục, bỏ 1 mục");
});

test("NC-240-W3 a message the app left unsent says why", () => {
  assert.match(ZALO_STATE.app_sent, /7 ngày/);
  assert.match(ZALO_STATE.app_off, /tắt nhận/);
  assert.match(ZALO_STATE.over_cap, /đủ số tin/);
  for (const k of ["app_sent", "app_off", "over_cap"]) assert.ok(REASONS[k]);
  assert.match(autoSent({ mode: "app_zalo", zalo: "skipped" }), /App không gửi/);
});

// ONE-192: the day plan lines of the morning brief.
import assert from "node:assert/strict";
import test from "node:test";
import { dayPlanLines } from "./app/lib/apps.mjs";

const ID = "6a1afc86-3c04-4399-9f4b-f0ae36d6ab5c";

test("day plan lines", () => {
  assert.deepEqual(dayPlanLines({ today: { request_id: ID, total: 3, done: 0, open: 3, overdue: 0, ceo: "asked" },
    yesterday: { request_id: ID, total: 4, done: 2, open: 2, overdue: 1 } }), [
    { text: "Kế hoạch hôm nay: 3 Việc CEO đã chia", href: `/requests/${ID}` },
    { text: "Kế hoạch hôm qua: 2/4 Việc xong, 2 còn mở (1 quá hạn)", href: `/requests/${ID}` }]);
  assert.deepEqual(dayPlanLines({ today: { request_id: "javascript:x", total: 0, ceo: "no_ceo" }, yesterday: null }), [
    { text: "Kế hoạch hôm nay: chưa có agent CEO hoạt động: anh tự chia ở trang Giao việc", href: null }]);
  assert.deepEqual(dayPlanLines({ today: null, yesterday: { total: 0 } }), []);
  assert.deepEqual(dayPlanLines(null), []);
});

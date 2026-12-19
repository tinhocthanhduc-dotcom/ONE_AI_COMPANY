// ONE-191 (L4 M2): yesterday's line in the morning brief and the app's daily figures on the content plan.
import assert from "node:assert/strict";
import test from "node:test";
import { yesterdayLine } from "./app/lib/apps.mjs";
import { statsText } from "./app/lib/contentplan.mjs";

test("yesterday line", () => {
  assert.equal(yesterdayLine({ planned: 3, posted: 1, late: 2, views: 1200, inquiries: 4 }),
    "Hôm qua: kế hoạch 3 bài, đã đăng 1, 2 bài trễ chưa đăng (tính đến nay), +1.200 lượt xem, 4 khách hỏi");
  assert.equal(yesterdayLine({ planned: 2, posted: 2, late: 0, views: 0, inquiries: 0 }), "Hôm qua: kế hoạch 2 bài, đã đăng 2, 0 khách hỏi");
  assert.equal(yesterdayLine({ planned: 0, posted: 0, late: 0, views: 5 }), null);
  assert.equal(yesterdayLine(null), null);
  assert.equal(yesterdayLine({ planned: "3<b>" }), null);
});

test("daily figures of an item", () => {
  assert.equal(statsText({ day: "2026-12-19", views: 1500, reactions: 4 }), "1.500 lượt xem · 4 cảm xúc (19/12)");
  assert.equal(statsText({ day: "x", views: 2 }), "2 lượt xem");
  assert.equal(statsText({ day: "2026-12-19" }), null);
  assert.equal(statsText(null), null);
  assert.equal(statsText({ views: "<script>" }), null);
});

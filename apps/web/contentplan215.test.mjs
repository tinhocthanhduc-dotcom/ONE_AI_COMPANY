import { test } from "node:test";
import assert from "node:assert/strict";
import { allowedPost } from "./app/lib/api.mjs";
import { itemBody, paceBody, paceOf, planBody } from "./app/lib/contentplan.mjs";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) for (const one of Array.isArray(v) ? v : [v]) data.append(k, one);
  return data;
}

test("NC-215-W1 pace form sends only the numbers that changed", () => {
  const shown = { month: "2027-01", was_oa_per_week: "7", was_google_per_week: "7", was_web_per_week: "2" };
  assert.deepEqual(paceBody(form({ ...shown, oa_per_week: "3", google_per_week: "7", web_per_week: "2" })),
    { month: "2027-01", oa_per_week: 3 });
  assert.deepEqual(paceBody(form({ ...shown, oa_per_week: "7" })), { month: "2027-01" });
  assert.deepEqual(paceBody(form({ ...shown, oa_per_week: "0" })), { month: "2027-01", oa_per_week: 0 });
  assert.equal(paceBody(form({ ...shown, oa_per_week: "8" })), null);
  assert.equal(paceBody(form({ ...shown, oa_per_week: "-1" })), null);
  assert.equal(paceBody(form({ month: "01/2027", oa_per_week: "3" })), null);
  assert.equal(allowedPost("/org/content-plan/pace"), true);
});

test("NC-215-W2 the form needs a number for every channel", () => {
  const pace = { web_per_week: 2, facebook_per_week: 14, video_per_week: 0, oa_per_week: 7, google_per_week: 7 };
  assert.deepEqual(paceOf(pace), pace);
  for (const bad of [null, {}, { ...pace, oa_per_week: 8 }, { ...pace, web_per_week: "2" }]) assert.equal(paceOf(bad), null);
});

test("NC-214-W3 plan and row forms carry Google Business", () => {
  const base = { month: "2027-01", web_per_week: "0", facebook_per_week: "0", google_per_week: "7" };
  assert.equal(planBody(form(base)).google_per_week, 7);
  assert.equal(planBody(form({ ...base, google_per_week: "8" })), null);
  const row = itemBody(form({ item_id: "11111111-2222-4333-8444-555555555555", google: "1", key_message: "Bền", broadcast: "1" }));
  assert.deepEqual(row.body, { key_message: "Bền" });
});

import { test } from "node:test";
import assert from "node:assert/strict";
import { allowedPost } from "./app/lib/api.mjs";
import { emptyDays, fillBody, itemBody, planBody } from "./app/lib/contentplan.mjs";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) for (const one of Array.isArray(v) ? v : [v]) data.append(k, one);
  return data;
}

test("NC-214-W1 fill form sends known channels and its API path is allowed", () => {
  assert.deepEqual(fillBody(form({ month: "2027-01", channels: ["google_business", "zalo_oa", "wordpress"] })),
    { month: "2027-01", channels: ["zalo_oa", "google_business"] });
  assert.equal(fillBody(form({ month: "2027-01" })), null);
  assert.equal(fillBody(form({ month: "01/2027", channels: "zalo_oa" })), null);
  assert.equal(allowedPost("/org/content-plan/fill"), true);
});

test("NC-214-W2 empty days count from tomorrow in Vietnam", () => {
  const now = new Date("2026-12-24T18:00:00Z"); // 25/12 in Vietnam
  assert.equal(emptyDays([], "zalo_oa", "2026-12", now), 6);
  assert.equal(emptyDays([{ channel: "zalo_oa", planned_on: "2026-12-26" }], "zalo_oa", "2026-12", now), 5);
  assert.equal(emptyDays([], "zalo_oa", "2027-01", now), 31);
});

test("NC-214-W3 plan and row forms carry Google Business", () => {
  const base = { month: "2027-01", web_per_week: "0", facebook_per_week: "0", google_per_week: "7" };
  assert.equal(planBody(form(base)).google_per_week, 7);
  assert.equal(planBody(form({ ...base, google_per_week: "8" })), null);
  const row = itemBody(form({ item_id: "11111111-2222-4333-8444-555555555555", google: "1", key_message: "Bền", broadcast: "1" }));
  assert.deepEqual(row.body, { key_message: "Bền" });
});

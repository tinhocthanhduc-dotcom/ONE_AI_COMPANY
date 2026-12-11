import { test } from "node:test";
import assert from "node:assert/strict";
import { allowedPost } from "./app/lib/api.mjs";
import { OPS, landingUrl, lines } from "./app/lib/ads.mjs";

const ID = "11111111-2222-4333-8444-555555555555";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  return data;
}

const GOOD = { name: "Tìm kiếm Q1", area: "Quận 1", keywords: "mực in\nmực in quận 1", headlines: "A\nB\nC",
  descriptions: "Mô tả một\nMô tả hai", landing_url: "https://shop.example/x", daily_budget: "150.000", days: "20" };

test("NC-102-W1 create a plan within Google's limits", () => {
  const r = OPS.create(form(GOOD));
  assert.deepEqual(r, ["/org/ad-plans", { name: "Tìm kiếm Q1", area: "Quận 1", keywords: ["mực in", "mực in quận 1"],
    headlines: ["A", "B", "C"], descriptions: ["Mô tả một", "Mô tả hai"], landing_url: "https://shop.example/x",
    daily_budget_minor: 150000, days: 20 }, "ad_plan_created"]);
  for (const bad of [{ headlines: "A\nB" }, { headlines: `${"x".repeat(31)}\nB\nC` }, { descriptions: "một" },
    { landing_url: "http://shop.example" }, { daily_budget: "5000" }, { days: "91" }, { keywords: "" }, { name: "" }]) {
    assert.equal(OPS.create(form({ ...GOOD, ...bad })), null, JSON.stringify(bad));
  }
  assert.equal(lines("a\n\n b ", "keywords").length, 2);
  assert.equal(landingUrl("https://u@shop.example"), null);
  assert.ok(allowedPost("/org/ad-plans") && allowedPost(`/org/ad-plans/${ID}/decide`) && allowedPost(`/org/ad-plans/${ID}/spend`));
  assert.ok(!allowedPost(`/org/ad-plans/${ID}/delete`));
});

test("NC-102-W2 decide, status and weekly spend", () => {
  assert.deepEqual(OPS.decide(form({ plan_id: ID, decision: "approve" })), [`/org/ad-plans/${ID}/decide`, { decision: "approve", note: "" }, "ad_plan_decided"]);
  assert.equal(OPS.decide(form({ plan_id: ID, decision: "reject" })), null);
  assert.equal(OPS.status(form({ plan_id: ID, status: "draft" })), null);
  assert.deepEqual(OPS.spend(form({ plan_id: ID, week_start: "2026-12-07", spend: "1.200.000", clicks: "50" }))[1],
    { week_start: "2026-12-07", spend_minor: 1200000, clicks: 50 });
  assert.equal(OPS.spend(form({ plan_id: ID, week_start: "2026-12-08", spend: "1" })), null); // not a Monday
});

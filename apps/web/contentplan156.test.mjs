import { test } from "node:test";
import assert from "node:assert/strict";
import { CHANNEL_LABELS, itemBody, planBody, STATE_LABELS } from "./app/lib/contentplan.mjs";

const ID = "11111111-2222-4333-8444-555555555555";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) {
    for (const one of Array.isArray(v) ? v : [v]) data.append(k, one);
  }
  return data;
}

test("NC-156-W1 plan form carries videos per week", () => {
  assert.deepEqual(planBody(form({ month: "2027-01", web_per_week: "0", facebook_per_week: "0", video_per_week: "2" })),
    { month: "2027-01", web_per_week: 0, facebook_per_week: 0, video_per_week: 2 });
  for (const bad of ["8", "-1", "x"]) {
    assert.equal(planBody(form({ month: "2027-01", web_per_week: "1", facebook_per_week: "0", video_per_week: bad })), null, bad);
  }
  assert.equal(planBody(form({ month: "2027-01", web_per_week: "0", facebook_per_week: "0", video_per_week: "0" })), null);
  assert.equal(CHANNEL_LABELS.video, "Video ngắn");
  assert.ok(STATE_LABELS.in_app);
});

test("NC-156-W2 video row form", () => {
  const base = { item_id: ID, video: "1", product: " Mực HP 12A ", key_message: " Bền, rẻ ", cta: "", platforms: ["tiktok", "reels", "tiktok"] };
  assert.deepEqual(itemBody(form(base)),
    { id: ID, body: { product: "Mực HP 12A", key_message: "Bền, rẻ", cta: "", platforms: ["tiktok", "reels"] } });
  for (const bad of [{ key_message: " " }, { platforms: [] }, { platforms: ["zalo"] }, { product: "x".repeat(201) },
    { cta: "a\u2028b" }, { key_message: "x".repeat(501) }]) {
    const values = { ...base, ...bad };
    if (Array.isArray(bad.platforms) && !bad.platforms.length) delete values.platforms;
    assert.equal(itemBody(form(values)), null, JSON.stringify(bad));
  }
  // A post row never sends video fields, even if they are posted.
  assert.deepEqual(itemBody(form({ item_id: ID, product: "x", platforms: ["zalo"], status: "planned" })),
    { id: ID, body: { status: "planned" } });
});

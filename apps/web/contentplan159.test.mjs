import { test } from "node:test";
import assert from "node:assert/strict";
import { CHANNEL_LABELS, itemBody, MAX_BROADCASTS, planBody } from "./app/lib/contentplan.mjs";

const ID = "11111111-2222-4333-8444-555555555555";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) {
    for (const one of Array.isArray(v) ? v : [v]) data.append(k, one);
  }
  return data;
}

test("NC-159-W1 plan form carries Zalo OA posts and broadcasts", () => {
  const base = { month: "2027-01", web_per_week: "0", facebook_per_week: "0", video_per_week: "0" };
  assert.deepEqual(planBody(form({ ...base, oa_per_week: "2", oa_broadcasts: "4" })),
    { month: "2027-01", web_per_week: 0, facebook_per_week: 0, video_per_week: 0, oa_per_week: 2, oa_broadcasts: 4 });
  assert.equal(planBody(form({ ...base, oa_per_week: "8", oa_broadcasts: "0" })), null);
  assert.equal(planBody(form({ ...base, oa_per_week: "1", oa_broadcasts: String(MAX_BROADCASTS + 1) })), null);
  assert.equal(planBody(form({ ...base, web_per_week: "1", oa_per_week: "0", oa_broadcasts: "1" })), null);
  assert.equal(planBody(form({ ...base, oa_per_week: "0", oa_broadcasts: "0" })), null);
  assert.equal(CHANNEL_LABELS.zalo_oa, "Zalo OA");
});

test("NC-159-W2 Zalo OA row form sends texts and broadcast, never platforms", () => {
  const base = { item_id: ID, oa: "1", product: " Mực HP 12A ", key_message: " Bền ", cta: "", broadcast: "1", platforms: ["tiktok"] };
  assert.deepEqual(itemBody(form(base)),
    { id: ID, body: { broadcast: true, product: "Mực HP 12A", key_message: "Bền", cta: "" } });
  const unticked = { ...base };
  delete unticked.broadcast;
  assert.equal(itemBody(form(unticked)).body.broadcast, false);
  assert.equal(itemBody(form({ ...base, key_message: " " })), null);
  // A post row never sends broadcast.
  assert.deepEqual(itemBody(form({ item_id: ID, broadcast: "1", status: "planned" })), { id: ID, body: { status: "planned" } });
});

import { test } from "node:test";
import assert from "node:assert/strict";
import { allowedPost } from "./app/lib/api.mjs";
import { itemBody, openItems, planBody, validMonth, vnMonth } from "./app/lib/contentplan.mjs";
import { facebookBody, wordpressBody } from "./app/lib/outbound.mjs";
import { SOURCE_ENTITIES } from "./app/lib/forms.mjs";

const ID = "11111111-2222-4333-8444-555555555555";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  return data;
}

test("NC-050-W1 plan and item forms", () => {
  assert.deepEqual(planBody(form({ month: "2027-01", web_per_week: "2", facebook_per_week: "3" })),
    { month: "2027-01", web_per_week: 2, facebook_per_week: 3, video_per_week: 0 });
  for (const bad of [{ month: "2027-13" }, { web_per_week: "8" }, { facebook_per_week: "15" }, { web_per_week: "0", facebook_per_week: "0" },
    { web_per_week: "-1" }, { month: "2027-1" }]) {
    assert.equal(planBody(form({ month: "2027-01", web_per_week: "2", facebook_per_week: "3", ...bad })), null, JSON.stringify(bad));
  }
  assert.deepEqual(itemBody(form({ item_id: ID, topic: " Mực in ", keyword: "", status: "skipped", planned_on: "2027-01-05" })),
    { id: ID, body: { topic: "Mực in", keyword: "", status: "skipped", planned_on: "2027-01-05" } });
  for (const bad of [{ item_id: "x" }, { topic: "a\u2028b" }, { status: "sent" }, { planned_on: "mai" }, { topic: "x".repeat(301) }]) {
    assert.equal(itemBody(form({ item_id: ID, topic: "ok", ...bad })), null, JSON.stringify(bad));
  }
  assert.ok(validMonth("2027-12") && !validMonth("2027-00"));
  assert.equal(vnMonth(new Date("2026-12-31T18:00:00Z")), "2027-01");  // already 1 January in Vietnam
  assert.equal(vnMonth(new Date("2026-12-31T16:00:00Z"), 1), "2027-01");
  assert.ok(allowedPost("/org/content-plan") && allowedPost(`/org/content-plan/items/${ID}`));
  assert.ok(!allowedPost("/org/content-plan/items/x") && !allowedPost(`/org/content-plan/${ID}`));
});

test("NC-050-W2 posts carry the plan item and an own-site link", () => {
  const base = { report_id: ID, draft_index: "0", title: "T", body: "B", message: "M" };
  assert.equal(wordpressBody(form({ ...base, plan_item_id: ID })).plan_item_id, ID);
  assert.equal(wordpressBody(form({ ...base, plan_item_id: "x" })), null);
  assert.ok(!("plan_item_id" in wordpressBody(form(base))) && !("link" in facebookBody(form(base))));
  assert.equal(facebookBody(form({ ...base, link: " https://shop.vn/a " })).link, "https://shop.vn/a");
  for (const bad of ["http://shop.vn", "javascript:alert(1)", "https://a b", "https://" + "x".repeat(500)]) {
    assert.equal(facebookBody(form({ ...base, link: bad })), null, bad);
  }
  const items = [{ id: ID, channel: "wordpress", status: "planned", state: "planned" },
    { id: ID, channel: "wordpress", status: "planned", state: "awaiting_approval" },
    { id: ID, channel: "wordpress", status: "skipped", state: "skipped" },
    { id: ID, channel: "facebook_page", status: "planned", state: "failed" }];
  assert.equal(openItems(items, "wordpress").length, 1);
  assert.equal(openItems(items, "facebook_page").length, 1);
  assert.ok(SOURCE_ENTITIES.orders.fields.some(([key]) => key === "campaign"));
});

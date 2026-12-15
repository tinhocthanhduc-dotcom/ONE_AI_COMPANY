import { test } from "node:test";
import assert from "node:assert/strict";
import { allowedPost } from "./app/lib/api.mjs";
import { navGroups } from "./app/lib/nav.mjs";
import { OPS, backTo, nextStages } from "./app/lib/inquiries.mjs";

const ID = "11111111-2222-4333-8444-555555555555";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  return data;
}

test("NC-098-W1 record an inquiry", () => {
  const good = { name: " Chị Lan ", phone: "0912 345 678", source: "zalo", source_detail: "", need: "Máy in A3" };
  assert.deepEqual(OPS.add(form(good)), ["/org/inquiries",
    { name: "Chị Lan", source: "zalo", source_detail: "", need: "Máy in A3", phone: "0912 345 678" }, "inquiry_added"]);
  assert.deepEqual(OPS.add(form({ ...good, phone: "", tax_code: "0312345678-001" }))[1].tax_code, "0312345678-001");
  for (const bad of [{ name: "" }, { source: "instagram" }, { phone: "" }, { phone: "abc" }, { phone: "", tax_code: "12" },
    { need: "x".repeat(1001) }]) {
    assert.equal(OPS.add(form({ ...good, ...bad })), null, JSON.stringify(bad));
  }
  assert.ok(allowedPost("/org/inquiries"));
});

test("NC-113-W1 campaign code read out by the customer", () => {
  const good = { name: "Chị Lan", phone: "0912345678", source: "zalo", source_detail: "", need: "" };
  assert.equal(OPS.add(form(good))[1].campaign_code, undefined);
  assert.equal(OPS.add(form({ ...good, campaign_code: " td 136x " }))[1].campaign_code, "TD136X");
  assert.equal(OPS.add(form({ ...good, campaign_code: "C-2611-TD0132" }))[1].campaign_code, "C-2611-TD0132");
  for (const bad of ["X", "-TD", "TD_1", "TD#1", "A".repeat(25), "0912345678", "0912-345-678"]) assert.equal(OPS.add(form({ ...good, campaign_code: bad })), null, bad);
});

test("NC-098-W2 stage forward only, lost with a reason", () => {
  assert.deepEqual(OPS.stage(form({ inquiry_id: ID, stage: "replied" })), [`/org/inquiries/${ID}/stage`, { stage: "replied" }, "inquiry_stage"]);
  assert.equal(OPS.stage(form({ inquiry_id: ID, stage: "lost" })), null);
  assert.deepEqual(OPS.stage(form({ inquiry_id: ID, stage: "lost", lost_reason: "Giá cao" }))[1], { stage: "lost", lost_reason: "Giá cao" });
  assert.equal(OPS.stage(form({ inquiry_id: ID, stage: "new" })), null);
  assert.equal(OPS.stage(form({ inquiry_id: "x", stage: "won" })), null);
  assert.deepEqual(nextStages("new"), ["replied", "quoted", "won", "lost"]);
  assert.deepEqual(nextStages("quoted"), ["won", "lost"]);
  assert.deepEqual(nextStages("won"), []);
  assert.deepEqual(nextStages("lost"), []);
  assert.ok(allowedPost(`/org/inquiries/${ID}/stage`));
  assert.ok(!allowedPost(`/org/inquiries/${ID}/erase`));
});

test("NC-098-W3 back only to the two pages, menu for admin", () => {
  assert.equal(backTo("/my"), "/my");
  assert.equal(backTo("https://evil.example"), "/inquiries");
  const links = (role) => navGroups(role).flatMap((g) => g.items.map((i) => i.href));
  assert.ok(links("admin").includes("/inquiries"));
  assert.ok(!links("operator").includes("/inquiries"));
});

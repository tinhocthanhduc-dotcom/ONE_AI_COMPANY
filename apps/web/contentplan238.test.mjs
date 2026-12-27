import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { itemBody } from "./app/lib/contentplan.mjs";
import { backFrom, byDay, dayTitle, daysLate, monthCells, monthRange, pickView, planHref, shortTopic, tabOf, toneOf, vnToday } from "./app/lib/contentplanview.mjs";

const ID = "11111111-2222-4333-8444-555555555555";
const TODAY = "2026-12-27";
const it = (state, planned_on = "2026-12-28", channel = "video") => ({ id: ID, state, planned_on, channel });

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.append(k, v);
  return data;
}

test("NC-238-01 every item sits in one tab; late and stuck items need the owner", () => {
  assert.equal(tabOf(it("in_app"), TODAY), "sap-dang");
  assert.equal(tabOf(it("in_app", TODAY), TODAY), "sap-dang"); // today is not late yet
  assert.equal(tabOf(it("in_app", "2026-12-26"), TODAY), "can-xu-ly");
  assert.equal(tabOf(it("planned", "2026-12-18"), TODAY), "can-xu-ly");
  for (const s of ["awaiting_approval", "failed", "needs_reconciliation", "rejected", "expired"]) assert.equal(tabOf(it(s), TODAY), "can-xu-ly", s);
  for (const s of ["sent", "posted"]) assert.equal(tabOf(it(s, "2026-12-01"), TODAY), "da-dang", s);
  assert.equal(tabOf(it("skipped", "2026-12-01"), TODAY), "bo-qua");
  assert.equal(daysLate(it("in_app", "2026-12-18"), TODAY), 9);
  assert.equal(daysLate(it("posted", "2026-12-18"), TODAY), 0);
  assert.equal(daysLate(it("skipped", "2026-12-18"), TODAY), 0);
  assert.equal(toneOf(it("in_app", "2026-12-18"), TODAY), "late");
  assert.equal(toneOf(it("failed"), TODAY), "bad");
  assert.equal(vnToday(new Date("2026-12-26T17:30:00Z")), TODAY); // already the 27th in Vietnam
});

test("NC-238-02 tabs and channels filter together; unknown values are ignored", () => {
  const items = [it("in_app", "2026-12-18", "facebook_page"), it("in_app", "2026-12-18"), it("planned"), it("posted", "2026-12-02", "wordpress"), it("skipped")];
  const all = pickView(items, {}, TODAY);
  assert.deepEqual([all.tab, all.shown.length], ["can-xu-ly", 2]);
  assert.deepEqual(all.counts, { "can-xu-ly": 2, "sap-dang": 1, "da-dang": 1, "bo-qua": 1, "tat-ca": 5 });
  const video = pickView(items, { xem: "can-xu-ly", kenh: "video" }, TODAY);
  assert.deepEqual([video.shown.length, video.counts["tat-ca"], video.channelTotal], [1, 3, 2]);
  const odd = pickView(items, { xem: "__proto__", kenh: "constructor", kieu: "x" }, TODAY);
  assert.deepEqual([odd.tab, odd.channel, odd.grid], ["can-xu-ly", "", false]);
  assert.equal(pickView([it("planned")], {}, TODAY).tab, "sap-dang");
  assert.equal(pickView([], {}, TODAY).tab, "tat-ca");
  // The grid shows the whole month whatever the tab, without skipped items.
  assert.equal(pickView(items, { xem: "da-dang", kieu: "lich" }, TODAY).shown.length, 4);
});

test("NC-238-03 days and month grid", () => {
  const items = [it("posted", "2026-12-20"), it("posted", "2026-12-02"), it("posted", "2026-12-20")];
  assert.deepEqual(byDay(items, "tat-ca").map((d) => [d.day, d.items.length]), [["2026-12-02", 1], ["2026-12-20", 2]]);
  assert.equal(byDay(items, "da-dang")[0].day, "2026-12-20");
  assert.equal(dayTitle("2026-12-18"), "Thứ Sáu 18/12");
  assert.equal(monthRange("2028-02").last, "2028-02-29");
  const cells = monthCells("2026-12", items); // 1 December 2026 is a Tuesday
  assert.equal(cells[0], null);
  assert.equal(cells[1].day, "2026-12-01");
  assert.equal(cells.length % 7, 0);
  assert.equal(cells.filter(Boolean).length, 31);
  assert.equal(cells.find((c) => c?.day === "2026-12-20").items.length, 2);
  assert.equal(shortTopic("Video giới thiệu: Mực 12A"), "Mực 12A");
  assert.equal(shortTopic("Mẹo dùng mực"), "Mẹo dùng mực");
});

test("NC-238-04 a saved row returns to the same filters; only known values reach the address", () => {
  const good = { month: "2026-12", xem: "can-xu-ly", kenh: "video", item_id: ID };
  assert.equal(backFrom(form(good)), `/content-plan?month=2026-12&xem=can-xu-ly&kenh=video&muc=${ID}`);
  assert.equal(backFrom(form({ month: "//evil.vn", xem: "https://evil.vn", kenh: "a&b", item_id: "x" })), "/content-plan");
  assert.equal(backFrom(form({})), "/content-plan");
  assert.equal(planHref({ month: "2026-12", kieu: "lich" }), "/content-plan?month=2026-12&kieu=lich");
});

test("NC-238-05 the skip button sends the status only; the edit form never sends a status", () => {
  assert.deepEqual(itemBody(form({ item_id: ID, month: "2026-12", xem: "sap-dang", kenh: "", status: "skipped" })), { id: ID, body: { status: "skipped" } });
  const page = readFileSync(new URL("./app/content-plan/page.js", import.meta.url), "utf8");
  const edit = page.slice(page.indexOf("function EditForm"), page.indexOf("function PlanRow"));
  assert.ok(edit.length > 500 && !/name="status"/.test(edit));
  assert.match(page, /name="status" value=\{skipped \? "planned" : "skipped"\}/);
});

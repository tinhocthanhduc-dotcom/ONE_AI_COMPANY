import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { itemBody, MAX_MESSAGE } from "./app/lib/contentplan.mjs";
import { actionsOf, backFrom, byDay, dayTitle, daysLate, monthCells, isSkipped, markerOf, monthRange, movedTo, nextStep, pickView, planHref, shortTopic, tabOf, toneOf, vnToday } from "./app/lib/contentplanview.mjs";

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
  assert.match(page, /name="status" value=\{actions\.status\}/);
  assert.match(page, /name="xem" value=\{view\.tab\}/);
  assert.match(page, /open: mine && !saved/);
});

test("NC-238-06 a skipped item whose post was already prepared is skipped everywhere and can be restored (review M1)", () => {
  for (const state of ["rejected", "expired", "awaiting_approval", "approved", "failed", "needs_reconciliation"]) {
    const item = { ...it(state, "2026-12-18", "facebook_page"), status: "skipped" };
    assert.ok(isSkipped(item), state);
    assert.deepEqual([tabOf(item, TODAY), toneOf(item, TODAY), daysLate(item, TODAY)], ["bo-qua", "off", 0], state);
    assert.deepEqual(actionsOf(item), { edit: false, status: "planned" }, state);
    assert.equal(pickView([item], { kieu: "lich" }, TODAY).shown.length, 0);
    assert.deepEqual(actionsOf({ ...item, status: "planned" }), { edit: true, status: "skipped" }, state);
  }
  // A post that went out stays posted, and offers nothing to change.
  const out = { ...it("sent"), status: "skipped" };
  assert.equal(tabOf(out, TODAY), "da-dang");
  assert.deepEqual(actionsOf(out), { edit: false, status: null });
});

test("NC-238-07 next step: a skipped item still points at a post waiting for approval; no useless advice", () => {
  const item = { ...it("awaiting_approval"), approval_id: ID };
  assert.deepEqual(nextStep(item, TODAY), { text: "Xem và duyệt", href: `/approvals#${ID}` });
  assert.equal(nextStep({ ...item, status: "skipped" }, TODAY).href, `/approvals#${ID}`);
  assert.equal(nextStep({ ...it("approved"), status: "skipped" }, TODAY).href, "/outbound");
  assert.equal(nextStep({ ...it("rejected"), status: "skipped" }, TODAY), null);
  for (const s of ["rejected", "expired"]) assert.doesNotMatch(nextStep(it(s), TODAY).text, /dời ngày/); // moving the day changes nothing
  assert.equal(nextStep(it("in_app"), TODAY), null);
  assert.match(nextStep(it("in_app", "2026-12-18"), TODAY).text, /dời ngày/);
  assert.equal(nextStep(it("posted", "2026-12-18"), TODAY), null);
});

test("NC-238-08 key message typed on several lines is saved as one line (review M2)", () => {
  const row = (channel, extra) => itemBody(form({ item_id: ID, [markerOf(channel)]: "1", ...extra }));
  assert.equal(row("google_business", { key_message: "Dòng 1\r\n  Dòng 2\n" }).body.key_message, "Dòng 1 Dòng 2");
  assert.equal(row("zalo_oa", { key_message: "\r\n" }), null); // still required
  assert.equal(row("zalo_oa", { key_message: "a\u2028b" }), null);
  assert.equal(row("zalo_oa", { key_message: `${"x".repeat(MAX_MESSAGE - 2)}\r\nx` }).body.key_message.length, MAX_MESSAGE);
  assert.equal(row("google_business", { key_message: "a", cta: "b\nc" }), null);
});

test("NC-238-09 every channel's form carries the marker its texts need", () => {
  const texts = { item_id: ID, key_message: "Bền", platforms: "tiktok" };
  assert.deepEqual(itemBody(form({ ...texts, [markerOf("video")]: "1" })).body, { key_message: "Bền", platforms: ["tiktok"] });
  assert.deepEqual(itemBody(form({ ...texts, [markerOf("zalo_oa")]: "1" })).body, { broadcast: false, key_message: "Bền" });
  assert.deepEqual(itemBody(form({ ...texts, [markerOf("google_business")]: "1" })).body, { key_message: "Bền" });
  assert.equal(markerOf("wordpress"), null);
  assert.equal(markerOf("facebook_page"), null);
  const page = readFileSync(new URL("./app/content-plan/page.js", import.meta.url), "utf8");
  assert.match(page, /\{marker \? <input type="hidden" name=\{marker\} value="1" \/> : null\}/);
});

test("NC-238-10 the page says where a saved row went when it left the list (review L2)", () => {
  const item = { ...it("in_app", "2026-12-18"), status: "skipped" };
  assert.equal(movedTo([item], pickView([item], { xem: "can-xu-ly" }, TODAY), ID, TODAY).tab.key, "bo-qua");
  assert.equal(movedTo([item], pickView([item], { xem: "bo-qua" }, TODAY), ID, TODAY), null);
  assert.equal(movedTo([item], pickView([item], { xem: "can-xu-ly" }, TODAY), "x", TODAY), null);
});

test("NC-238-11 the save route goes back to the same filters and row, on success and on bad input", async (t) => {
  const { POST } = await import("./app/actions/content-plan-item/route.js");
  t.mock.method(globalThis, "fetch", async () => new Response("{}", { status: 200, headers: { "content-type": "application/json" } }));
  const send = async (extra) => {
    const request = new Request("http://localhost/actions/content-plan-item", { method: "POST", headers: { origin: "http://localhost", host: "localhost" },
      body: form({ item_id: ID, month: "2026-12", xem: "can-xu-ly", kenh: "video", ...extra }) });
    request.cookies = { get: () => ({ value: "a".repeat(43) }) };
    return (await POST(request)).headers.get("location");
  };
  const back = `/content-plan?month=2026-12&xem=can-xu-ly&kenh=video&muc=${ID}`;
  assert.equal(await send({ status: "skipped" }), `${back}&ok=plan_changed`);
  assert.equal(await send({ status: "sent" }), `${back}&error=input`);
});

// ONE-229: ONE learns the owner's wording; the page shows [tên khách], the API keeps {khach}.
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { allowedPost } from "./app/lib/api.mjs";
import { OPS } from "./app/lib/aistaff.mjs";
import { SLOTS, TEMPLATE_KEYS, shown, stored, wordingView } from "./app/lib/wordings.mjs";

const ID = "0f94c31d-d6d3-4df8-beed-24270aff119d";
const form = (entries) => { const f = new FormData(); for (const [k, v] of Object.entries(entries)) f.set(k, v); return f; };

test("NC-229-21 slots round-trip between the page and the API", () => {
  const s = "Dạ {khach}, còn {so_tien} hạn {den_han}. {la}";
  assert.equal(shown(s), "Dạ [tên khách], còn [số tiền] hạn [ngày đến hạn]. {la}");
  assert.equal(stored(shown(s)), s);
  assert.equal(stored("[ Tên  khách ] [khác]"), "{khach} [khác]");
  const api = readFileSync("../api/wording.py", "utf8");
  for (const [k, v] of Object.entries(SLOTS)) assert.ok(api.includes(`"${k}": "${v}"`), k);
  for (const k of TEMPLATE_KEYS) assert.ok(api.includes(`"${k}":`), k);
});

test("NC-229-22 form operations", () => {
  assert.deepEqual(OPS["wording-use"](form({ wording: ID, after: "Chào [tên khách]." })), [`/org/agent-staff/wordings/${ID}`, { on: true, after: "Chào {khach}." }, "wording_on"]);
  assert.deepEqual(OPS["wording-off"](form({ wording: ID })), [`/org/agent-staff/wordings/${ID}`, { on: false }, "wording_off"]);
  assert.deepEqual(OPS["wording-edit"](form({ template: "collect.remind1", before: "Cảm ơn {khach}.", after: " " }))[1], { template: "collect.remind1", before: "Cảm ơn {khach}.", after: "" });
  for (const bad of [{ template: "x", before: "a", after: "b" }, { template: "collect.remind1", before: "", after: "b" }, { template: "collect.remind1", before: "a", after: "x".repeat(701) }, { template: "collect.remind1", before: "a" }]) assert.equal(OPS["wording-edit"](form(bad)), null);
  assert.equal(OPS["wording-use"](form({ wording: "x", after: "a" })), null);
  assert.ok(allowedPost("/org/agent-staff/wordings") && allowedPost(`/org/agent-staff/wordings/${ID}`));
  assert.ok(!allowedPost("/org/agent-staff/wordings/x"));
});

test("NC-229-23 view leaves out malformed rows", () => {
  assert.deepEqual(wordingView(null), { templates: [], proposed: [] });
  const w = { id: ID, from: "A.", to: "", status: "proposed", seen: 3 };
  const v = wordingView({ templates: [{ template: "collect.remind1", title: "Nhắc nợ lần 1", sentences: ["A.", 5], slots: ["khach", "x"], often_dropped: true, sent: 1, skipped: 6, wordings: [w, { id: "x" }] }, { template: "la" }] });
  assert.equal(v.templates.length, 1);
  assert.deepEqual([v.proposed.length, v.proposed[0].title, v.templates[0].slots, v.templates[0].dropped], [1, "Nhắc nợ lần 1", ["[tên khách]"], { sent: 1, skipped: 6 }]);
});

test("NC-229-24 page: own tab, notice on the messages tab, no client-side HTML", () => {
  const page = readFileSync("app/ai-staff/page.js", "utf8");
  assert.match(page, /part === "words" \? <Wordings view=\{words\}/);
  assert.match(page, /words\.proposed\.length \? \(?\s*<p className="note-warn">/);
  const part = readFileSync("app/ai-staff/Wordings.js", "utf8");
  assert.doesNotMatch(part, /dangerouslySetInnerHTML/);
  assert.match(readFileSync("app/actions/ai-staff/route.js", "utf8"), /"\/ai-staff\?xem=words"/);
});

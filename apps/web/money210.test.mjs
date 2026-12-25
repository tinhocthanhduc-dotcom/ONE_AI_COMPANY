import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { OPS } from "./app/lib/aistaff.mjs";
import { moneyCards } from "./app/lib/money.mjs";

const id = (n) => `00000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
const card = (over = {}) => ({ kind: "collect", items: [{ id: id(1), case_id: id(2), title: "Thu nợ A", body: "Dạ chào", amount_minor: 1000000 }],
  ready: 1, amount_minor: 1000000, with_app: 0, changed: 0, hand: 0, hand_minor: 0, paused: false, synced_at: "2026-12-24T01:00:00+00:00", stale: false, ...over });
const view = (...cards) => moneyCards({ status: 200, body: { cards } });

test("NC-210-W1 a card carries its money and one button; the ticked ids are what the action sends", () => {
  const [c] = view(card());
  assert.deepEqual([c.title, c.count, c.sum, c.send, c.notes.length], ["Nhắc nợ", 1, "tổng nợ 1.000.000 đ", true, 0]);
  const f = new FormData();
  f.set("op", "decide"); f.set("decision", "zalo"); f.append("id", c.items[0].id);
  assert.deepEqual(OPS.decide(f), ["/org/agent-staff/drafts/zalo", { ids: [id(1)] }, "ai_zalo_many"]);
});

test("NC-210-W2 no button on stale figures, on calls, or with nothing ready", () => {
  assert.equal(view(card({ stale: true }))[0].send, false);
  assert.equal(view(card({ items: [], ready: 0, hand: 3, hand_minor: 5000000 }))[0].send, false);
  const [c] = view({ kind: "calls", items: [{ case_id: id(3), title: "Gọi B", amount_minor: 2000000, debt: true }], ready: 1, amount_minor: 2000000, stale: false });
  assert.deepEqual([c.send, c.calls, c.items[0].amount, c.href], [false, true, "nợ 2.000.000 đ", "/ai-staff?xem=calls"]);
});

test("NC-210-W3 messages left out of the button are said, with the reason", () => {
  assert.match(view(card({ hand: 2, hand_minor: 3000000 }))[0].notes[0], /2 tin app không gửi Zalo được \(3\.000\.000 đ\)/);
  assert.match(view(card({ hand: 2, paused: true }))[0].notes[0], /đang tắt ở Tin gửi đi/);
  assert.match(view(card({ changed: 1 }))[0].notes[0], /số nợ đã đổi/);
  assert.equal(view(card({ ready: 53 }))[0].more, 52);
});

test("NC-210-W4 bad answers and bad ids are dropped", () => {
  assert.equal(moneyCards({ status: 403 }), null);
  assert.deepEqual(view({ kind: "constructor" }, null, 3), []);
  assert.equal(view(card({ items: [{ id: "x", case_id: id(2) }] }))[0].send, false);
});

test("NC-210-W5 the home page asks for the cards only for the owner, and the card shows each message", () => {
  const page = readFileSync(new URL("./app/page.js", import.meta.url), "utf8");
  assert.match(page, /role === "owner" \? load\("\/org\/money-cards"\)/);
  const c = readFileSync(new URL("./app/lib/MoneyCards.js", import.meta.url), "utf8");
  assert.match(c, /\{i\.body \? <span className="draft-body">\{i\.body\}/);
});

test("NC-210-W6 sending from the card returns to the home page with its notice", () => {
  assert.match(readFileSync("app/lib/MoneyCards.js", "utf8"), /MoneyCards\(\{ cards, status, back = "home" \}\)/);
  assert.match(readFileSync("app/actions/ai-staff/route.js", "utf8"), /\{ home: "\/", morning: "\/morning" \}\[form\.get\("back"\)\] \|\| "\/ai-staff"/);
  assert.match(readFileSync("app/page.js", "utf8"), /<Notice ok=\{notice\?\.ok\}/);
});

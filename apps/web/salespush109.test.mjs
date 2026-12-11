import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { OPS } from "./app/lib/cases.mjs";
import { pushRows } from "./app/lib/revenue.mjs";
import { myAction } from "./app/lib/staff.mjs";

const ID = "0b92a139-1111-4111-8111-111111111111";
const form = (values) => {
  const f = new FormData();
  for (const [k, v] of Object.entries(values)) f.append(k, v);
  return f;
};

test("NC-109-W1 'Chuyển sang báo giá' for staff and admin", () => {
  assert.deepEqual(myAction(form({ case_id: ID, action: "to_quote", note: "máy in A3" })),
    [`/org/my/cases/${ID}/to-quote`, { note: "máy in A3" }, "my_to_quote"]);
  assert.deepEqual(myAction(form({ case_id: ID, action: "to_quote" }))[1], { note: "" });
  assert.equal(myAction(form({ case_id: "x", action: "to_quote" })), null);
  assert.equal(myAction(form({ case_id: ID, action: "to_quote", note: "x".repeat(501) })), null);
  assert.deepEqual(OPS.to_quote(form({ case_id: ID, note: "" })), [`/org/cases/${ID}/to-quote`, { note: "" }, "case_to_quote"]);
  assert.equal(OPS.to_quote(form({ case_id: "nope" })), null);
});

test("NC-109-W2 'quoting' is never a plain move; the buttons follow the API flags", () => {
  const admin = readFileSync("app/cases/[id]/page.js", "utf8");
  assert.match(admin, /n\.form_only !== true/);
  assert.match(admin, /c\.to_quote === true/);
  const my = readFileSync("app/my/page.js", "utf8");
  assert.match(my, /c\.to_quote === true/);
  assert.match(my, /c\.moves_on === true/);
});

test("NC-109-W3 monthly report rows: fixed order, safe numbers, known reasons only", () => {
  const rows = pushRows({ processes: {
    upsell: { opened: 3, open_now: 2, quoted: 1, ordered: 1, money_minor: 18_500_000, lost: { price: 1, hack: 9 } },
    winback: { opened: "9", money_minor: 1.5 } } });
  assert.deepEqual(rows.map((r) => r.key), ["winback", "upsell"]);
  assert.equal(rows[0].opened, 0);
  assert.equal(rows[0].money, 0);
  assert.equal(rows[1].money, 18_500_000);
  assert.equal(rows[1].lost, "Chê giá 1");
  assert.deepEqual(pushRows(null).map((r) => r.opened), [0, 0]);
  assert.match(readFileSync("app/revenue/page.js", "utf8"), /\/org\/sales-push\?month=/);
});

test("NC-110-W1 money field only where the process takes it; hand-closed money shown apart", () => {
  const my = readFileSync("app/my/page.js", "utf8");
  assert.match(my, /c\.staff_amount === true \? <label>Số tiền đã thu/);
  assert.match(readFileSync("app/revenue/page.js", "utf8"), /manual_money_minor/);
});

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { allowedPost } from "./app/lib/api.mjs";
import { OPS } from "./app/lib/cases.mjs";
import { quoteLines } from "./app/lib/quote.mjs";
import { myAction } from "./app/lib/staff.mjs";

const ID = "0b92a139-1111-4111-8111-111111111111";
const form = (values) => {
  const f = new FormData();
  for (const [k, v] of Object.entries(values)) f.append(k, v);
  return f;
};

test("NC-086-W1 quote lines: code, quantity, price in đồng; empty rows skipped; bad rows refused", () => {
  assert.deepEqual(quoteLines(form({ code_1: "M12A", qty_1: "2", price_1: "250.000", code_2: "", qty_2: "", price_2: "" })),
    [{ code: "M12A", quantity: 2, unit_price_minor: 250000 }]);
  assert.deepEqual(quoteLines(form({ code_1: "M12A", qty_1: "1,5", price_1: "1000" }))[0].quantity, 1.5);
  assert.equal(quoteLines(form({})), null);
  assert.equal(quoteLines(form({ code_1: "M12A", qty_1: "0", price_1: "1" })), null);
  assert.equal(quoteLines(form({ code_1: "M12A", qty_1: "2", price_1: "abc" })), null);
  assert.equal(quoteLines(form({ code_1: "<x>", qty_1: "2", price_1: "1" })), null);
  assert.equal(quoteLines(form({ code_1: "M12A", qty_1: "", price_1: "1" })), null);
});

test("NC-086-W2 staff open a quote case and enter the quote; owner enters one on the case page", () => {
  assert.deepEqual(myAction(form({ action: "open_quote", title: "Báo giá mực", customer_code: "KH01" })),
    ["/org/my/cases", { process: "quote", title: "Báo giá mực", note: "", customer_code: "KH01" }, "my_quote_opened"]);
  assert.equal(myAction(form({ action: "open_quote", title: "" })), null);
  const [path, body] = myAction(form({ case_id: ID, action: "quote", code_1: "M12A", qty_1: "2", price_1: "250000" }));
  assert.equal(path, `/org/my/cases/${ID}/quote`);
  assert.deepEqual(body.lines, [{ code: "M12A", quantity: 2, unit_price_minor: 250000 }]);
  assert.equal(myAction(form({ case_id: "x", action: "quote", code_1: "M12A", qty_1: "2", price_1: "1" })), null);
  assert.equal(OPS.quote(form({ case_id: ID, code_1: "M12A", qty_1: "1", price_1: "1" }))[0], `/org/cases/${ID}/quote`);
  for (const p of ["/org/my/cases", `/org/my/cases/${ID}/quote`, `/org/cases/${ID}/quote`]) assert.ok(allowedPost(p), p);
  assert.ok(!allowedPost("/org/my/cases/x/quote"));
});

test("NC-086-W3 staff page never shows cost or margin; owner page does", () => {
  const my = readFileSync("app/my/page.js", "utf8");
  assert.doesNotMatch(my, /cost_minor|margin_bp/);
  assert.match(my, /c\.form === "quote"\) main\.push\(<QuoteForm/); // ONE-141: CaseActions
  const owner = readFileSync("app/cases/[id]/page.js", "utf8");
  assert.match(owner, /margin_bp/);
});

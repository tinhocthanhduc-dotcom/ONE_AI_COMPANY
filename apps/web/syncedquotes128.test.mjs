// ONE-128: the Báo giá page lists quotes synced from the sales software (read-only).
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { QUOTE_STATUS, quoteStatusSummary, syncedQuoteRows } from "./app/lib/salespages.mjs";

const ID = "11111111-2222-4333-8444-555555555555";

test("NC-128-W1 rows: uuid only, known status labels, ONE code shape checked, order kept apart", () => {
  const rows = syncedQuoteRows([
    { id: ID, number: "BG-26-00017", status: "sent", total_minor: 550000, one_ref: "ONE-38F4DDC4", customer: "Khách thử",
      order: { code: "DH-1", total_minor: 550000, matched_by: "ref" } },
    { id: "not-a-uuid", number: "X" },
    { id: ID.replace("1", "9"), status: "weird", total_minor: "9", one_ref: "ONE-1'><script>", order: { matched_by: "customer" } },
  ]);
  assert.equal(rows.length, 2);
  assert.equal(rows[0].status, "Đã gửi khách");
  assert.equal(rows[0].one_ref, "ONE-38F4DDC4");
  assert.equal(rows[0].order.by_ref, true);
  assert.equal(rows[1].status, "—");
  assert.equal(rows[1].one_ref, null);
  assert.equal(rows[1].total_minor, 0);
  assert.equal(rows[1].order.by_ref, false);
  assert.deepEqual(syncedQuoteRows(null), []);
  assert.deepEqual(Object.keys(QUOTE_STATUS), ["draft", "sent", "accepted", "rejected", "cancelled"]);
});

test("NC-128-W2 status summary in fixed order, zero and unknown left out", () => {
  assert.equal(quoteStatusSummary({ accepted: 2, draft: 1, sent: 0, unknown: 4 }), "Nháp 1 · Khách đồng ý 2");
  assert.equal(quoteStatusSummary(null), "");
});

test("NC-128-W3 page reads only and links the ONE code to the inquiry row", () => {
  const funnel = readFileSync("app/lib/SalesFunnel.js", "utf8");
  assert.match(funnel, /\/org\/synced-quotes\?month=\$\{m\}/);
  assert.match(funnel, /\/inquiries#kh-\$\{q\.one_ref\}/);
  assert.doesNotMatch(funnel, /method="post"|dangerouslySetInnerHTML/);
  const inquiries = readFileSync("app/inquiries/page.js", "utf8");
  assert.match(inquiries, /`kh-\$\{i\.ref\}`/);
});

import { test } from "node:test";
import assert from "node:assert/strict";
import { PROFILE_FIELDS } from "./app/lib/forms.mjs";
import { quoteLink, quoteSummary } from "./app/lib/inquiries.mjs";

test("NC-119-W1 quote link follows only http(s) pages", () => {
  const good = "https://ban-hang.example.invalid/bao-gia/moi?one_ref=ONE-A1B2C3D4&source=website";
  assert.equal(quoteLink(good), good);
  assert.equal(quoteLink("http://192.0.2.10:8000/bao-gia/moi?one_ref=ONE-A1B2C3D4"), "http://192.0.2.10:8000/bao-gia/moi?one_ref=ONE-A1B2C3D4");
  for (const bad of ["javascript:alert(1)", "data:text/html,x", "https://u:p@x.invalid/", "not a url", null, 5, "https://x.invalid/" + "a".repeat(600)]) {
    assert.equal(quoteLink(bad), null, String(bad));
  }
});

test("NC-119-W2 quote summary and profile field", () => {
  assert.equal(quoteSummary({ number: "BG-0012", status: "sent", total_minor: 2000000 }), "BG-0012 · đã gửi khách · 2.000.000đ");
  assert.equal(quoteSummary({ status: "weird" }), "Báo giá");
  assert.equal(quoteSummary(null), "");
  assert.ok(PROFILE_FIELDS.some(([name, , max]) => name === "quote_url" && max === 300));
});

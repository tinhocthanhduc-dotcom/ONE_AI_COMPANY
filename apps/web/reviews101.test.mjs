import { test } from "node:test";
import assert from "node:assert/strict";
import { allowedPost } from "./app/lib/api.mjs";
import { navGroups } from "./app/lib/nav.mjs";
import { OPS, backTo, reviewUrl } from "./app/lib/reviewasks.mjs";

const ID = "11111111-2222-4333-8444-555555555555";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  return data;
}

test("NC-101-W1 result: asked with review and referral, others need a reason", () => {
  const url = `/org/review-asks/${ID}/result`;
  assert.deepEqual(OPS.result(form({ ask_id: ID, result: "asked", reviewed: "1" })), [url, { result: "asked", reviewed: true, note: "" }, "review_result"]);
  assert.deepEqual(OPS.result(form({ ask_id: ID, result: "asked", ref_name: "Chị Hoa", ref_phone: "0987000222", ref_need: "Mực" }))[1],
    { result: "asked", reviewed: false, note: "", referral: { name: "Chị Hoa", phone: "0987000222", need: "Mực" } });
  assert.equal(OPS.result(form({ ask_id: ID, result: "asked", ref_name: "Không số" })), null);
  assert.equal(OPS.result(form({ ask_id: ID, result: "asked", ref_phone: "0987000222" })), null);
  assert.equal(OPS.result(form({ ask_id: ID, result: "declined" })), null);
  assert.deepEqual(OPS.result(form({ ask_id: ID, result: "declined", note: "Bận" }))[1], { result: "declined", note: "Bận" });
  assert.equal(OPS.result(form({ ask_id: "x", result: "asked" })), null);
  assert.equal(OPS.result(form({ ask_id: ID, result: "pending" })), null);
  assert.ok(allowedPost(url) && allowedPost("/org/review-asks/settings"));
  assert.equal(backTo("/my"), "/my");
  assert.equal(backTo("https://evil.example"), "/reviews");
});

test("NC-101-W2 review link: Google Maps/Business https only", () => {
  for (const good of ["https://g.page/r/abc/review", "https://maps.app.goo.gl/AbCd", "https://www.google.com/maps/place/X", ""]) {
    assert.equal(reviewUrl(good), good, good);
  }
  for (const bad of ["http://g.page/r/x", "https://evil.example/x", "https://g.page:8443/x", "https://u@g.page/x",
    "https://www.google.com/search?q=x", "javascript:alert(1)", "https://g.page/x#y",
    "https://www.google.com/maps/../url?q=x", "https://g.page/%2e%2e/x", "https://search.google.com/search?q=x"]) {
    assert.equal(reviewUrl(bad), null, bad);
  }
  assert.deepEqual(OPS.settings(form({ review_url: "https://g.page/r/abc/review" })), ["/org/review-asks/settings", { review_url: "https://g.page/r/abc/review" }, "review_settings"]);
  assert.equal(OPS.settings(form({ review_url: "https://evil.example/x" })), null);
});

test("NC-101-W3 menu for admin only", () => {
  const links = (role) => navGroups(role).flatMap((g) => g.items.map((i) => i.href));
  assert.ok(links("admin").includes("/reviews"));
  assert.ok(!links("operator").includes("/reviews"));
});

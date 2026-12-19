// ONE-190 (L4 M1): the content plan shows items the marketing app posted, with the link it reported.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { STATE_LABELS, postLink } from "./app/lib/contentplan.mjs";

test("posted state has a label", () => {
  assert.equal(STATE_LABELS.posted, "app Marketing đã đăng");
});

test("only a plain https link is shown", () => {
  assert.equal(postLink("https://www.facebook.com/123_456"), "https://www.facebook.com/123_456");
  assert.equal(postLink("http://example.com/a"), null);
  assert.equal(postLink("javascript:alert(1)"), null);
  assert.equal(postLink("https://a.vn/x y"), null);
  assert.equal(postLink('https://a.vn/"><script>'), null);
  assert.equal(postLink(null), null);
  assert.equal(postLink("https://a.vn/" + "x".repeat(500)), null);
});

test("content plan page links the post safely", () => {
  const page = readFileSync(new URL("./app/content-plan/page.js", import.meta.url), "utf8");
  assert.match(page, /href=\{postLink\(i\.post_url\)\}/);
  assert.match(page, /rel="noopener noreferrer nofollow"/);
});

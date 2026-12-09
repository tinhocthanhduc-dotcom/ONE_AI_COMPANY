import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

const page = readFileSync("app/approvals/page.js", "utf8");

test("NC-077-01 cards keep every decision guard of the old page", () => {
  assert.match(page, /!WEB_DECIDABLE\.includes\(r\.action_type\) \? <p>Loại này chỉ xem/);
  assert.match(page, /r\.action_type\.startsWith\("outbound\."\) && !owner \? <p>Chỉ chủ \(owner\) duyệt được/);
  assert.match(page, /: admin \? \["approved", "rejected"\]\.map/);
  assert.match(page, /<form key=\{d\} method="post" action="\/actions\/approval-decide" className="decide">/);
  assert.doesNotMatch(page, /dangerouslySetInnerHTML/);
  assert.doesNotMatch(page, /style=\{\{/); // look moved to globals.css
});

test("NC-077-02 the type filter only narrows the list; unknown ?type shows everything", () => {
  assert.match(page, /const filter = Object\.hasOwn\(FILTERS, type\) \? type : null;/);
  assert.match(page, /const rows = filter \? all\.filter\(\(r\) => FILTERS\[filter\]\[1\]\.includes\(r\.action_type\)\) : all;/);
  // Hidden payloads never feed the card title.
  assert.match(page, /if \(p\.hidden\) return "Nội dung chỉ admin\/owner xem được";/);
});

test("NC-078-03 approvals heading counts the filtered list when a filter is on", () => {
  const page = readFileSync("app/approvals/page.js", "utf8");
  assert.match(page, /filter \? `\$\{rows\.length\} việc chờ duyệt/);
});

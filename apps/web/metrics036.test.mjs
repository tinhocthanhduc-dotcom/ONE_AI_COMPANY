import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

test("NC-036-06 metrics page: admin/owner only, read-only, no raw HTML, no customer names", () => {
  const page = readFileSync("app/metrics/page.js", "utf8");
  assert.match(page, /if \(role !== "admin" && role !== "owner"\) \{/);
  assert.match(page, /load\(`\/org\/business-metrics\?from=\$\{range\.from\}&to=\$\{range\.to\}`\)/);
  assert.doesNotMatch(page, /dangerouslySetInnerHTML/);
  assert.doesNotMatch(page, /method="post"/);
  assert.doesNotMatch(page, /display_name|customer_name/);
  const nav = readFileSync("app/lib/messages.js", "utf8");
  assert.match(nav, /role === "admin" \|\| role === "owner" \? <> · <Link href="\/costs">Chi phí<\/Link> · <Link href="\/metrics">Số liệu<\/Link>/);
});

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { navGroups } from "./app/lib/nav.mjs";

test("NC-036-06 metrics page: admin/owner only, read-only, no raw HTML, no customer names", () => {
  const page = readFileSync("app/metrics/page.js", "utf8");
  assert.match(page, /if \(role !== "admin" && role !== "owner"\) \{/);
  assert.match(page, /load\(`\/org\/business-metrics\?from=\$\{range\.from\}&to=\$\{range\.to\}`\)/);
  assert.doesNotMatch(page, /dangerouslySetInnerHTML/);
  assert.doesNotMatch(page, /method="post"/);
  assert.doesNotMatch(page, /display_name|customer_name/);
  // ONE-074: the menu is data (navGroups); the metrics link shows only to admin/owner.
  const hrefs = (role) => navGroups(role).flatMap((g) => g.items.map((i) => i.href));
  assert.ok(hrefs("admin").includes("/metrics") && hrefs("owner").includes("/metrics"));
  assert.ok(!hrefs("operator").includes("/metrics") && !hrefs("viewer").includes("/metrics"));
});

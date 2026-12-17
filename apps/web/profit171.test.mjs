import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { navGroups } from "./app/lib/nav.mjs";

const hrefs = (groups) => groups.flatMap((g) => g.items.map((i) => i.href));

test("ONE-171 Lãi thật is in the menu for marketplace shops only, admin+", () => {
  assert.ok(hrefs(navGroups("owner", false, "marketplace")).includes("/profit"));
  assert.ok(!hrefs(navGroups("owner", false, "")).includes("/profit"));
  assert.ok(!hrefs(navGroups("viewer", false, "marketplace")).includes("/profit"));
  const page = readFileSync("app/profit/page.js", "utf8");
  assert.match(page, /role !== "admin" && role !== "owner"/);
  assert.match(page, /<Nav [^>]*sales=\{me\.body\?\.sales_model\} \/>/);
  // The month reaches the API only in the checked YYYY-MM form.
  assert.match(page, /\/\^\\d\{4\}-\(0\[1-9\]\|1\[0-2\]\)\$\//);
  assert.doesNotMatch(page, /dangerouslySetInnerHTML/);
});

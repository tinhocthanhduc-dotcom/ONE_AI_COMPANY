import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { navGroups } from "./app/lib/nav.mjs";

test("NC-082-W1 brief: admin menu, read-only page, home panel", () => {
  const hrefs = (role) => navGroups(role).flatMap((g) => g.items.map((i) => i.href));
  assert.ok(hrefs("admin").includes("/brief") && hrefs("owner").includes("/brief"));
  assert.ok(!hrefs("operator").includes("/brief") && !hrefs("viewer").includes("/brief"));
  const page = readFileSync(new URL("./app/brief/page.js", import.meta.url), "utf8");
  assert.doesNotMatch(page, /method="post"|dangerouslySetInnerHTML/); // nothing to submit: the brief is read-only
  assert.match(page, /\/org\/briefs\/live\/\$\{kind\}/);
  const home = readFileSync(new URL("./app/page.js", import.meta.url), "utf8");
  assert.match(home, /admin \? load\("\/org\/briefs\?kind=morning"\)/);
});

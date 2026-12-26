// ONE-230: short menu for a busy owner; pages with nothing on them fold away, none is lost.
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { SHORT_MAX, UNUSED_TITLE, canShorten, foldUnused, navGroups, shortGroups } from "./app/lib/nav.mjs";

const hrefs = (gs) => gs.flatMap((g) => g.items.map((i) => i.href));

test("NC-230-21 unused pages move to one folded group at the end; nothing disappears or appears", () => {
  const all = navGroups("owner");
  const got = foldUnused(all, ["/ads", "/repairs", "/la"]);
  assert.deepEqual([...hrefs(got)].sort(), [...hrefs(all)].sort());
  const last = got.at(-1);
  assert.deepEqual([last.title, last.open, last.items.map((i) => i.href)], [UNUSED_TITLE, false, ["/repairs", "/ads"]]);
  assert.ok(!hrefs(got.slice(0, -1)).includes("/ads"));
  for (const none of [[], undefined, "x"]) assert.equal(foldUnused(all, none), all);
  const marketing = all.find((g) => g.title === "Marketing").items.map((i) => i.href);
  assert.ok(!foldUnused(all, marketing).some((g) => g.title === "Marketing")); // no empty heading
});

test("NC-230-22 short menu: at most five links the person may see", () => {
  assert.deepEqual(hrefs(shortGroups(navGroups("owner"))), ["/", "/morning", "/approvals", "/my", "/ask"]);
  assert.deepEqual(hrefs(shortGroups(navGroups("admin"))), ["/", "/approvals", "/my", "/ask", "/effect"]);
  assert.deepEqual(hrefs(shortGroups(navGroups("admin", false, "marketplace"))), ["/", "/approvals", "/my", "/ask", "/revenue"]);
  assert.equal(SHORT_MAX, 5);
  assert.deepEqual(["owner", "admin", "operator", "viewer", undefined].map(canShorten), [true, true, false, false, false]);
});

test("NC-230-23 pages named by the API are menu pages; the step bar still knows every page", () => {
  const api = readFileSync("../api/menu.py", "utf8");
  const pages = [...api.matchAll(/^ {4}"(\/[a-z-]+)": \(/gm)].map((m) => m[1]);
  assert.ok(pages.length > 10);
  const all = hrefs(navGroups("owner"));
  for (const p of pages) assert.ok(all.includes(p), p);
  const m = readFileSync("app/lib/messages.js", "utf8");
  assert.match(m, /<FlowBar hrefs=\{all\.flatMap/);
  assert.match(m, /action="\/actions\/menu"/);
  assert.match(readFileSync("app/lib/session.js", "utf8"), /export const load = cache\(/);
});

// ONE-161: "Tin gửi đi" page helpers: owner switch form, filters, reason words; menu and allowed API path.
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { allowedPost } from "./app/lib/api.mjs";
import { navGroups } from "./app/lib/nav.mjs";
import { FILTERS, countBy, filterKey, pick, reason, switchBody } from "./app/lib/sendswitches.mjs";
import { vnTime } from "./app/lib/datetime.mjs";

const form = (o) => ({ get: (k) => (Object.hasOwn(o, k) ? o[k] : null) });

test("NC-161-01 switch form: known kinds and 0/1 only", () => {
  assert.deepEqual(switchBody(form({ kind: "debt_reminder", enabled: "0" })), { kind: "debt_reminder", enabled: false });
  assert.deepEqual(switchBody(form({ kind: "customer_all", enabled: "1" })), { kind: "customer_all", enabled: true });
  assert.deepEqual(switchBody(form({ kind: "zns_order_confirm", enabled: "0" })), { kind: "zns_order_confirm", enabled: false });
  for (const bad of [{ kind: "x", enabled: "1" }, { kind: "debt_reminder", enabled: "true" }, { kind: "debt_reminder" }, {}, { kind: "__proto__", enabled: "1" }]) {
    assert.equal(switchBody(form(bad)), null, JSON.stringify(bad));
  }
});

test("NC-161-02 filters whitelist and counts", () => {
  assert.equal(filterKey("failed"), "failed");
  assert.equal(filterKey("constructor"), "all");
  assert.equal(filterKey(undefined), "all");
  const rows = [{ status: "sent" }, { status: "held" }, { status: "queued" }, { status: "cancelled" }, { status: "failed" }];
  assert.equal(pick(rows, "queued").length, 2);
  assert.equal(pick(rows, "nope").length, 5);
  assert.deepEqual(countBy(rows), { all: 5, sent: 1, queued: 2, failed: 1, blocked: 1 });
  assert.deepEqual(Object.keys(FILTERS), ["all", "sent", "queued", "failed", "blocked"]);
});

test("NC-161-03 reason words never echo an unknown code", () => {
  assert.equal(reason("rule_7d"), "Khách đã nhận 1 tin trong 7 ngày");
  assert.equal(reason("<script>"), "Lý do khác");
  assert.equal(reason("hasOwnProperty"), "Lý do khác");
  assert.equal(reason(null), "");
});

test("NC-161-04 menu under Khách hàng for admin/owner only; POST path allowed", () => {
  const items = (role) => navGroups(role).flatMap((g) => g.items.map((i) => i.href));
  assert.ok(items("owner").includes("/messages") && items("admin").includes("/messages"));
  assert.ok(!items("operator").includes("/messages") && !items("viewer").includes("/messages"));
  const group = navGroups("owner").find((g) => g.items.some((i) => i.href === "/messages"));
  assert.equal(group.title, "Khách hàng");
  assert.ok(allowedPost("/org/send-switches"));
  assert.ok(!allowedPost("/org/send-switches/x"));
});

test("NC-161-05 page: only the owner gets switch forms; time is Vietnam clock", () => {
  const page = readFileSync(new URL("./app/messages/page.js", import.meta.url), "utf8");
  assert.ok(page.includes('if (!owner) return <span'));
  assert.ok(page.includes("{owner ? (\n            <form method=\"post\" action=\"/actions/send-switch\">"));
  assert.equal(vnTime("2026-12-15T01:05:00Z"), "08:05");
  assert.equal(vnTime("x"), "");
});

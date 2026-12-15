import { test } from "node:test";
import assert from "node:assert/strict";
import { count, monthRef, rate, splitChannels } from "./app/lib/channelboard.mjs";
import { SOURCES } from "./app/lib/inquiries.mjs";
import { navGroups } from "./app/lib/nav.mjs";

test("NC-162-W1 counts show a dash for missing data, never a fake zero", () => {
  assert.equal(count(null), "–");
  assert.equal(count(undefined), "–");
  assert.equal(count(-1), "–");
  assert.equal(count(1.5), "–");
  assert.equal(count(0), "0");
  assert.equal(count(12500), (12500).toLocaleString("vi-VN"));
});

test("NC-162-W2 rate, month and channel split", () => {
  assert.equal(rate(1, 4), "25%");
  assert.equal(rate(0, 0), "–");
  assert.equal(rate(null, 3), "–");
  assert.equal(monthRef("2026-12"), "2026-12");
  assert.equal(monthRef("2026-13"), null);
  assert.equal(monthRef("x"), null);
  const parts = splitChannels({ channels: [{ key: "tiktok", content: true }, { key: "phone_call", content: false }, null, { content: true }] });
  assert.deepEqual(parts.content.map((r) => r.key), ["tiktok"]);
  assert.deepEqual(parts.direct.map((r) => r.key), ["phone_call"]);
  assert.deepEqual(splitChannels(null), { content: [], direct: [] });
});

test("NC-162-W3 new inquiry sources and menu", () => {
  for (const key of ["zalo_oa", "tiktok", "youtube", "new_business"]) assert.ok(SOURCES[key], key);
  const items = (role) => navGroups(role).flatMap((g) => g.items);
  assert.ok(items("admin").some((i) => i.href === "/channel-board"));
  assert.ok(!items("operator").some((i) => i.href === "/channel-board"));
});

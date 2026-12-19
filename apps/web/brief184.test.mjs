import { test } from "node:test";
import assert from "node:assert/strict";

test("NC-184-W1 today's work lines", async () => {
  const { workLines } = await import("./app/lib/apps.mjs");
  assert.deepEqual(workLines({ content: { wordpress: 2 }, apps: [{ name: "App", running: 1, starting: 0, ending: 1 }] }),
    ["Nội dung: 2 bài web", "App: 1 chiến dịch đang chạy, 1 hết hạn hôm nay"]);
  assert.deepEqual(workLines(null), []);
});

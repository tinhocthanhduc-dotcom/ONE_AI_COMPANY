import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { allowedPost } from "./app/lib/api.mjs";

test("NC-236-W1 the calendar can ask to replace repeated videos", () => {
  assert.equal(allowedPost("/org/content-plan/videos/refresh"), true);
  assert.equal(allowedPost("/org/content-plan/videos"), false);
  assert.match(readFileSync(new URL("./app/content-plan/page.js", import.meta.url), "utf8"), /action="\/actions\/content-plan-videos"/);
  const messages = readFileSync(new URL("./app/lib/messages.js", import.meta.url), "utf8");
  for (const key of ["plan_videos", "plan_videos_same"]) assert.match(messages, new RegExp(`^  ${key}: `, "m"));
});

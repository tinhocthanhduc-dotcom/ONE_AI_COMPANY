import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { appNotes } from "./app/lib/apps.mjs";

test("NC-206-01 app notes: only well-formed notes, week label, at most 5", () => {
  assert.deepEqual(appNotes(null), []);
  const ok = { app: "App Marketing", period: "2026-12-14", text: "Tuần qua khách hỏi tăng." };
  assert.deepEqual(appNotes([ok, { app: 1, period: "2026-12-14", text: "x" }, { app: "A", period: "x", text: "y" },
    { app: "A", period: "2026-12-14", text: "  " }]), [{ app: "App Marketing", text: ok.text, week: "14/12" }]);
  assert.equal(appNotes(Array(9).fill(ok)).length, 5);
});

test("NC-206-02 brief page shows notes as text in the morning brief", () => {
  const page = readFileSync("app/brief/page.js", "utf8");
  assert.match(page, /kind === "morning" && appNotes\(b\.app_notes\)\.length/);
  assert.doesNotMatch(page, /dangerouslySetInnerHTML/);
});

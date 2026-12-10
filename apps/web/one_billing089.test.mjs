import assert from "node:assert/strict";
import test from "node:test";
import { OUTCOMES } from "./app/lib/cases.mjs";

test("ONE-089: outcomes of ONE's own billing cases have Vietnamese labels", () => {
  for (const k of ["issued", "paid", "extended", "paused", "write_off", "not_needed"]) assert.ok(OUTCOMES[k], k);
});

test("ONE-090: lead case outcomes have Vietnamese labels", () => {
  for (const k of ["won", "lost", "not_needed"]) assert.ok(OUTCOMES[k], k);
});

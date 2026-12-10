import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { OUTCOMES } from "./app/lib/cases.mjs";
import { myAction } from "./app/lib/staff.mjs";

const ID = "0b92a139-1111-4111-8111-111111111111";
const form = (values) => {
  const f = new FormData();
  for (const [k, v] of Object.entries(values)) f.append(k, v);
  return f;
};

test("NC-085-W1 closing a case with a reason: known outcome, reason required", () => {
  const [path, body] = myAction(form({ case_id: ID, action: "done", outcome: "price", note: "chê giá" }));
  assert.equal(path, `/org/my/cases/${ID}/done`);
  assert.deepEqual(body, { note: "chê giá", outcome: "price" });
  assert.equal(myAction(form({ case_id: ID, action: "done", outcome: "price", note: "" })), null);
  assert.equal(myAction(form({ case_id: ID, action: "done", outcome: "hack", note: "x" })), null);
  assert.deepEqual(myAction(form({ case_id: ID, action: "done", note: "" }))[1], { note: "" });
  for (const k of ["ordered", "no_need", "bought_elsewhere", "price", "not_reached"]) assert.ok(OUTCOMES[k], k);
  const page = readFileSync("app/my/page.js", "utf8");
  assert.match(page, /c\.staff_outcomes\.filter\(\(o\) => Object\.hasOwn\(OUTCOMES, o\)\)/);
});

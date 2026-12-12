import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { allowedPost } from "./app/lib/api.mjs";
import { OPS, OUTCOMES, promiseBody } from "./app/lib/cases.mjs";
import { myAction } from "./app/lib/staff.mjs";

const ID = "0b92a139-1111-4111-8111-111111111111";
const form = (values) => {
  const f = new FormData();
  for (const [k, v] of Object.entries(values)) f.append(k, v);
  return f;
};

test("NC-084-W1 promise to pay: checked day and amount, own case or admin path", () => {
  assert.deepEqual(promiseBody(form({ promised_on: "2026-12-12", amount_minor: "800.000", note: " gọi lại " })),
    { promised_on: "2026-12-12", note: "gọi lại", amount_minor: 800000 });
  assert.equal(promiseBody(form({ promised_on: "12/12/2026" })), null);
  assert.equal(promiseBody(form({ promised_on: "2026-12-12", amount_minor: "1.5" })), null);
  const [path, body, ok] = myAction(form({ case_id: ID, action: "promise", promised_on: "2026-12-12" }));
  assert.equal(path, `/org/my/cases/${ID}/promise`);
  assert.deepEqual([body, ok], [{ promised_on: "2026-12-12", note: "" }, "my_promise"]);
  assert.equal(OPS.promise(form({ case_id: ID, promised_on: "2026-12-12" }))[0], `/org/cases/${ID}/promise`);
  assert.equal(OPS.promise(form({ case_id: "x", promised_on: "2026-12-12" })), null);
  assert.ok(allowedPost(`/org/my/cases/${ID}/promise`) && allowedPost(`/org/cases/${ID}/promise`));
  assert.ok(!allowedPost(`/org/my/cases/${ID}/promised`));
  for (const k of ["paid", "partly_paid", "stop_credit", "write_off", "legal"]) assert.ok(OUTCOMES[k], k);
});

test("NC-084-W2 the promise form shows only on a step that takes one", () => {
  for (const page of ["app/my/page.js", "app/cases/[id]/page.js"]) {
    const src = readFileSync(page, "utf8");
    assert.match(src, /\{c\.promise \? \(|if \(c\.promise\) main\.push\(/, page); // ONE-141: /my builds its action row in CaseActions
    assert.match(src, /type="date" name="promised_on" required/, page);
  }
});

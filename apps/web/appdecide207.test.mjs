import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { OPS, appTask } from "./app/lib/cases.mjs";

const ID = "11111111-2222-4333-8444-555555555555";

test("NC-207-01 approve op posts the decision for the case", () => {
  const f = new FormData();
  f.set("case_id", ID);
  assert.deepEqual(OPS.app_approve(f), [`/org/cases/${ID}/app-decision`, { action: "approve" }, "app_decided"]);
  f.set("case_id", "../x");
  assert.equal(OPS.app_approve(f), null);
});

test("NC-207-02 button only for the owner, when the app allows it and nothing is open", () => {
  const body = (decision, actions = ["approve"]) => ({ app_task: { actions, decision } });
  assert.equal(appTask(body(null), "owner").canApprove, true);
  assert.equal(appTask(body(null), "admin").canApprove, false);
  assert.equal(appTask(body(null, []), "owner").canApprove, false);
  assert.equal(appTask(body({ status: "pending" }), "owner").canApprove, false);
  assert.match(appTask(body({ status: "pending" }), "owner").note, /chờ app làm/);
  const failed = appTask(body({ status: "failed", error: "low_seo" }), "owner");
  assert.equal(failed.canApprove, true);
  assert.match(failed.note, /không làm được/);
  const expired = appTask(body({ status: "failed", error: "expired" }), "owner");
  assert.equal(expired.canApprove, true);
  assert.match(expired.note, /hết hạn/);
  assert.deepEqual(appTask({}, "owner"), { canApprove: false, note: "" });
  const page = readFileSync("app/cases/[id]/page.js", "utf8");
  assert.match(page, /c\.status === "open" && app\.canApprove/);
  assert.match(page, /name="op" value="app_approve"/);
});

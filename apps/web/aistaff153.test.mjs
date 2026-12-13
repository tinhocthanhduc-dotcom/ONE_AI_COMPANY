import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { allowedPost } from "./app/lib/api.mjs";
import { OPS, ZALO_STATE } from "./app/lib/aistaff.mjs";
import { SCOPES } from "./app/lib/apps.mjs";

const ID = "11111111-2222-4333-8444-555555555555";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  return data;
}

test("NC-153-W1 Gửi qua Zalo / Lấy lại: one draft id, allowed paths only", () => {
  assert.deepEqual(OPS.zalo(form({ draft: ID })), [`/org/agent-staff/drafts/${ID}/zalo`, {}, "ai_zalo"]);
  assert.deepEqual(OPS["zalo-cancel"](form({ draft: ID })), [`/org/agent-staff/drafts/${ID}/zalo-cancel`, {}, "ai_zalo_back"]);
  for (const bad of [{}, { draft: "x" }, { draft: `${ID}/../x` }]) {
    assert.equal(OPS.zalo(form(bad)), null);
    assert.equal(OPS["zalo-cancel"](form(bad)), null);
  }
  assert.ok(allowedPost(`/org/agent-staff/drafts/${ID}/zalo`) && allowedPost(`/org/agent-staff/drafts/${ID}/zalo-cancel`));
  assert.equal(allowedPost(`/org/agent-staff/drafts/${ID}/zalo-send`), false);
});

test("NC-153-W2 page: button only when an app sends; held messages cannot be marked sent by hand", () => {
  const page = readFileSync(new URL("./app/ai-staff/page.js", import.meta.url), "utf8");
  assert.match(page, /zaloApp && !inApp\(d\)/);
  assert.match(page, /inApp\(d\) \? null : <button type="submit" form={`sent-/);
  assert.deepEqual(Object.keys(ZALO_STATE), ["queued", "claimed", "no_chat", "failed"]);
});

test("NC-153-W3 App kết nối: send scope labelled and off by default for a new app", () => {
  assert.ok(SCOPES["messages.send"]);
  const page = readFileSync(new URL("./app/apps/page.js", import.meta.url), "utf8");
  assert.match(page, /defaultChecked={k !== "messages.send"}/);
});

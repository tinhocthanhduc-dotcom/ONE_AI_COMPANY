import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { allowedPost } from "./app/lib/api.mjs";
import { OPS, ZALO_STATE } from "./app/lib/aistaff.mjs";
import { OFF_BY_DEFAULT, SCOPES, appAction } from "./app/lib/apps.mjs";

const ID = "11111111-2222-4333-8444-555555555555";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  return data;
}

test("NC-153-W1 Gửi qua Zalo / Lấy lại: one draft id, allowed paths only", () => {
  assert.deepEqual(OPS.zalo(form({ draft: ID, body: " Tin trong ô " })), [`/org/agent-staff/drafts/${ID}/zalo`, { body: "Tin trong ô" }, "ai_zalo"]);
  assert.equal(OPS.zalo(form({ draft: ID })), null); // the text in the box always goes along (review #324 L1)
  assert.equal(OPS.zalo(form({ draft: ID, body: "x".repeat(1501) })), null);
  assert.deepEqual(OPS["zalo-cancel"](form({ draft: ID })), [`/org/agent-staff/drafts/${ID}/zalo-cancel`, {}, "ai_zalo_back"]);
  for (const bad of [{}, { draft: "x" }, { draft: `${ID}/../x` }]) {
    assert.equal(OPS.zalo(form({ ...bad, body: "x" })), null);
    assert.equal(OPS["zalo-cancel"](form(bad)), null);
  }
  assert.ok(allowedPost(`/org/agent-staff/drafts/${ID}/zalo`) && allowedPost(`/org/agent-staff/drafts/${ID}/zalo-cancel`));
  assert.equal(allowedPost(`/org/agent-staff/drafts/${ID}/zalo-send`), false);
});

test("NC-153-W2 page: button only when an app sends; held messages cannot be marked sent by hand", () => {
  const page = readFileSync(new URL("./app/ai-staff/page.js", import.meta.url), "utf8");
  assert.match(page, /zaloApp && !inApp\(d\)/);
  // "Gửi qua Zalo" submits the edit form, so the text in the box goes with it; that form carries no hidden op.
  assert.match(page, /form={`edit-\$\{d.id\}`} name="op" value="zalo"/);
  assert.match(page, /form={`edit-\$\{d.id\}`} name="op" value="edit"/);
  assert.doesNotMatch(page, /Hidden id={`edit-/);
  assert.match(page, /inApp\(d\) \? null : <button type="submit" form={`sent-/);
  assert.deepEqual(Object.keys(ZALO_STATE), ["queued", "claimed", "no_chat", "failed", "app_sent", "app_off", "over_cap"]);  // ONE-240: the last three
});

test("NC-153-W3 App kết nối: send scope labelled and off by default for a new app", () => {
  assert.ok(SCOPES["messages.send"]);
  const page = readFileSync(new URL("./app/apps/page.js", import.meta.url), "utf8");
  assert.match(page, /defaultChecked={!OFF_BY_DEFAULT.includes\(k\)}/);
  assert.ok(OFF_BY_DEFAULT.includes("messages.send"));
});

test("NC-153-W4 nguồn khách của app: one source id or untie", () => {
  const f = (v) => form({ op: "customer_source", app_id: ID, ...v });
  assert.deepEqual(appAction(f({ source_id: ID })), [`/org/apps/${ID}/customer-source`, { source_id: ID }, "app_source"]);
  assert.deepEqual(appAction(f({ source_id: "" }))[1], { source_id: null });
  assert.equal(appAction(f({ source_id: "x" })), null);
  assert.equal(appAction(form({ op: "customer_source", source_id: ID })), null);
  assert.ok(allowedPost(`/org/apps/${ID}/customer-source`));
});

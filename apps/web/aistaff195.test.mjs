import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { allowedPost } from "./app/lib/api.mjs";
import { OPS, zaloManyOk } from "./app/lib/aistaff.mjs";

const A = "11111111-2222-4333-8444-555555555555";
const B = "11111111-2222-4333-8444-666666666666";

function form(values) {
  const data = new FormData();
  for (const [k, v] of values) data.append(k, v);
  return data;
}

test("NC-195-W1 Gửi qua Zalo các tin đã chọn: ticked ids only, allowed path", () => {
  const f = form([["decision", "zalo"], ["id", A], ["id", B]]);
  assert.deepEqual(OPS.decide(f), ["/org/agent-staff/drafts/zalo", { ids: [A, B] }, "ai_zalo_many"]);
  assert.equal(OPS.decide(form([["decision", "zalo"]])), null);
  assert.equal(OPS.decide(form([["decision", "zalo"], ["id", A], ["id", A]])), null);
  assert.equal(OPS.decide(form([["decision", "zalo"], ["id", "x"]])), null);
  assert.equal(OPS.decide(form([["decision", "zalo"], ...Array.from({ length: 51 }, () => ["id", A])])), null);
  assert.ok(allowedPost("/org/agent-staff/drafts/zalo"));
  assert.equal(allowedPost("/org/agent-staff/drafts/zalo-all"), false);
});

test("NC-195-W2 notice says when messages stayed with the owner", () => {
  assert.equal(zaloManyOk("ai_zalo_many", { queued: 3, skipped: {} }), "ai_zalo_many");
  assert.equal(zaloManyOk("ai_zalo_many", { queued: 2, skipped: { no_customer: 1 } }), "ai_zalo_some");
  assert.equal(zaloManyOk("ai_zalo_many", { queued: 0, skipped: { queued: 2 } }), "ai_zalo_none");
  assert.equal(zaloManyOk("ai_sent", { queued: 0, skipped: { x: 1 } }), "ai_sent");
  assert.equal(zaloManyOk("ai_zalo_many", null), "ai_zalo_many");
  const messages = readFileSync(new URL("./app/lib/messages.js", import.meta.url), "utf8");
  for (const k of ["ai_zalo_many", "ai_zalo_some", "ai_zalo_none"]) assert.match(messages, new RegExp(`\\n  ${k}: "`), k);
});

test("NC-195-W3 page: bulk Zalo button only with a sending app; select all skips held messages", () => {
  const page = readFileSync(new URL("./app/ai-staff/page.js", import.meta.url), "utf8");
  assert.match(page, /\{zaloApp \? <button type="submit" name="decision" value="zalo"/);
  assert.match(page, /defaultChecked=\{all && i < MAX_DECIDE && !inApp\(d\)\}/);
});

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { allowedPost } from "./app/lib/api.mjs";
import { navGroups } from "./app/lib/nav.mjs";
import { MAX_DECIDE, OPS } from "./app/lib/aistaff.mjs";

const ID = "11111111-2222-4333-8444-555555555555";
const ID2 = "11111111-2222-4333-8444-555555555556";

function form(values, ids = []) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  for (const id of ids) data.append("id", id);
  return data;
}

test("NC-139-W1 department on/off: known departments only", () => {
  assert.deepEqual(OPS.department(form({ department: "finance", enabled: "1" })), ["/org/agent-staff/departments", { department: "finance", enabled: true }, "ai_on"]);
  assert.deepEqual(OPS.department(form({ department: "sales", enabled: "0" }))[1], { department: "sales", enabled: false });
  for (const bad of [{ department: "owner", enabled: "1" }, { department: "finance", enabled: "yes" }, { department: "finance" }]) {
    assert.equal(OPS.department(form(bad)), null, JSON.stringify(bad));
  }
  assert.ok(allowedPost("/org/agent-staff/departments") && allowedPost("/org/agent-staff/drafts/decide"));
});

test("NC-139-W2 decide: 1-50 distinct ids, sent or skip", () => {
  assert.deepEqual(OPS.decide(form({ decision: "sent" }, [ID, ID2])), ["/org/agent-staff/drafts/decide", { ids: [ID, ID2], decision: "sent" }, "ai_sent"]);
  assert.equal(OPS.decide(form({ decision: "skip" }, [ID]))[2], "ai_skip");
  assert.equal(OPS.decide(form({ decision: "sent" })), null);
  assert.equal(OPS.decide(form({ decision: "sent" }, [ID, ID])), null);
  assert.equal(OPS.decide(form({ decision: "sent" }, ["x"])), null);
  assert.equal(OPS.decide(form({ decision: "send" }, [ID])), null);
  const many = Array.from({ length: MAX_DECIDE + 1 }, (_, i) => `11111111-2222-4333-8444-${String(i).padStart(12, "0")}`);
  assert.equal(OPS.decide(form({ decision: "sent" }, many)), null);
});

test("NC-139-W3 menu: owner only; the page never sends anything itself", () => {
  const links = (role) => navGroups(role).flatMap((g) => g.items.map((i) => i.href));
  assert.ok(links("owner").includes("/ai-staff"));
  for (const role of ["admin", "operator", "viewer"]) assert.ok(!links(role).includes("/ai-staff"), role);
  const page = readFileSync("app/ai-staff/page.js", "utf8");
  assert.match(page, /action="\/actions\/ai-staff"/);
  assert.doesNotMatch(page, /fetch\(|outbound/);
});

test("NC-140-W1 the page lists the owner's calls for today", () => {
  const page = readFileSync("app/ai-staff/page.js", "utf8");
  assert.match(page, /Anh gọi hôm nay/);
  assert.match(page, /isUuid\(c\?\.case_id\)/);
});

test("NC-146-W1 edit and redraft: one draft id, text 1-1500", () => {
  assert.deepEqual(OPS.edit(form({ draft: ID, body: "  Chào anh  " })), [`/org/agent-staff/drafts/${ID}/edit`, { body: "Chào anh" }, "ai_edited"]);
  assert.equal(OPS.edit(form({ draft: ID, body: "   " })), null);
  assert.equal(OPS.edit(form({ draft: ID, body: "x".repeat(1501) })), null);
  assert.equal(OPS.edit(form({ draft: "x", body: "Chào" })), null);
  assert.deepEqual(OPS.redraft(form({ draft: ID })), [`/org/agent-staff/drafts/${ID}/redraft`, {}, "ai_redrafted"]);
  assert.equal(OPS.redraft(form({ draft: "../x" })), null);
  assert.ok(allowedPost(`/org/agent-staff/drafts/${ID}/edit`) && allowedPost(`/org/agent-staff/drafts/${ID}/redraft`));
  assert.ok(!allowedPost(`/org/agent-staff/drafts/${ID}/send`));
  const page = readFileSync("app/ai-staff/page.js", "utf8");
  assert.match(page, /Soạn lại/);
  assert.match(page, /Lưu bản sửa/);
});

test("NC-148-W1 copy takes the text in the box, saved or not", () => {
  const page = readFileSync("app/ai-staff/page.js", "utf8");
  assert.match(page, /id=\{`body-\$\{d\.id\}`\}/);
  assert.match(page, /sourceId=\{`body-\$\{d\.id\}`\}/);
  assert.match(readFileSync("app/lib/CopyButton.js", "utf8"), /getElementById\(sourceId\)/);
});

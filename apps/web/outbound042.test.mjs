import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { allowedPost } from "./app/lib/api.mjs";
import { WEB_DECIDABLE } from "./app/lib/forms.mjs";
import { prepareBody, sendableDrafts, validEmail } from "./app/lib/outbound.mjs";

const ID = "3e18aa97-3a6a-40eb-8343-0e7a1f2d6b23";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  return data;
}

test("NC-042-W1 prepare form builds one plain e-mail and refuses header tricks", () => {
  const base = { report_id: ID, draft_index: "1", to: " khach@example.com ", subject: " Nhắc lịch ", body: "Chào anh,\r\nCần mực báo em." };
  assert.deepEqual(prepareBody(form(base)),
    { report_id: ID, draft_index: 1, to: "khach@example.com", subject: "Nhắc lịch", body: "Chào anh,\nCần mực báo em." });
  for (const bad of [{ to: "a@example.com\nBcc: b@example.com" }, { to: "a@example.com, b@example.com" }, { to: "khach" },
    { subject: "Hi\r\nBcc: x@example.com" }, { body: "   " }, { body: "x".repeat(5001) }, { report_id: "x" }, { draft_index: "-1" },
    { draft_index: "100" }, { body: "a\u0000b" }]) {
    assert.equal(prepareBody(form({ ...base, ...bad })), null, JSON.stringify(bad));
  }
  assert.ok(validEmail("a.b@shop.vn"));
  assert.equal(validEmail("a@localhost"), false);
});

test("NC-042-W2 drafts come only from Sales/CSKH and Marketing reports", () => {
  const sales = { id: ID, kind: "sales", report: { drafts: [{ customer_name: "Khách A", subject: "S", message: "M" }, { message: " " }] } };
  assert.deepEqual(sendableDrafts(sales), [{ index: 0, label: "Khách A", subject: "S", body: "M" }]);
  const marketing = { id: ID, kind: "marketing", report: { drafts: [{ title: "T", body: "B" }] } };
  assert.deepEqual(sendableDrafts(marketing), [{ index: 0, label: "T", subject: "T", body: "B" }]);
  assert.deepEqual(sendableDrafts({ id: ID, kind: "finance", report: { drafts: [{ title: "T", body: "B" }] } }), []);
  assert.deepEqual(sendableDrafts({ id: "x", kind: "sales", report: sales.report }), []);
});

test("NC-042-W3 only the outbound endpoints are added; e-mail is decided by the owner on the web", () => {
  assert.ok(allowedPost("/org/outbound/prepare"));
  assert.ok(allowedPost(`/org/outbound/${ID}/reconcile`));
  for (const path of ["/org/outbound", `/org/outbound/${ID}`, `/org/outbound/${ID}/send`, "/org/outbound/prepare/x"]) {
    assert.equal(allowedPost(path), false, path);
  }
  assert.ok(WEB_DECIDABLE.includes("outbound.email"));
  assert.equal(WEB_DECIDABLE.includes("outbound.zalo"), false);
  const page = readFileSync(new URL("./app/approvals/page.js", import.meta.url), "utf8");
  assert.match(page, /r\.action_type\.startsWith\("outbound\."\) && !owner/);
  assert.match(page, /p\.to/);
  const task = readFileSync(new URL("./app/tasks/[id]/page.js", import.meta.url), "utf8");
  assert.match(task, /admin \? <><Prepare/);
});

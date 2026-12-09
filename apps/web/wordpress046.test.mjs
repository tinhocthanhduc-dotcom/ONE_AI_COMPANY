import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { allowedDelete, allowedPost } from "./app/lib/api.mjs";
import { WEB_DECIDABLE } from "./app/lib/forms.mjs";
import { postableDrafts, vnLocalToIso, wordpressBody, wordpressConnectionBody } from "./app/lib/outbound.mjs";

const ID = "3e18aa97-3a6a-40eb-8343-0e7a1f2d6b23";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  return data;
}

test("NC-046-W1 post form: plain text, optional Vietnam publish time", () => {
  const base = { report_id: ID, draft_index: "0", title: " Mực in giá tốt ", body: "Đoạn 1\r\n\r\nĐoạn 2", publish_at: "" };
  assert.deepEqual(wordpressBody(form(base)),
    { report_id: ID, draft_index: 0, title: "Mực in giá tốt", body: "Đoạn 1\n\nĐoạn 2", publish_at: null });
  assert.equal(wordpressBody(form({ ...base, publish_at: "2026-12-20T09:30" })).publish_at, "2026-12-20T09:30:00+07:00");
  for (const bad of [{ title: "" }, { title: "a\nb" }, { title: "x".repeat(201) }, { body: " " }, { body: "x".repeat(20001) },
    { body: "a\u0000b" }, { publish_at: "2026-02-30T09:00" }, { publish_at: "tomorrow" }, { report_id: "x" }, { draft_index: "100" }]) {
    assert.equal(wordpressBody(form({ ...base, ...bad })), null, JSON.stringify(bad));
  }
  assert.equal(vnLocalToIso("2026-12-31T23:59"), "2026-12-31T23:59:00+07:00");
  assert.equal(vnLocalToIso("2026-12-31 23:59"), null);
});

test("NC-046-W2 only Marketing drafts with title and text can be posted", () => {
  const row = { id: ID, kind: "marketing", report: { drafts: [{ title: "T", body: "B" }, { title: "", body: "B" }, { title: "T2", body: " " }] } };
  assert.deepEqual(postableDrafts(row), [{ index: 0, title: "T", body: "B" }]);
  assert.deepEqual(postableDrafts({ ...row, kind: "sales" }), []);
  assert.deepEqual(postableDrafts({ ...row, id: "x" }), []);
});

test("NC-046-W3 connection form needs https host, a plain user and a long password", () => {
  const base = { site_url: "https://shop.example.com", username: "one-author", app_password: "abcd efgh ijkl mnop qrst uvwx" };
  assert.deepEqual(wordpressConnectionBody(form(base)), base);
  for (const bad of [{ site_url: "http://shop.example.com" }, { site_url: "https://shop.example.com:8443" }, { site_url: "https://a@b.com" },
    { site_url: "https://shop.example.com/?x=1" }, { username: "a:b" }, { username: "a\nb" }, { app_password: "short" }]) {
    assert.equal(wordpressConnectionBody(form({ ...base, ...bad })), null, JSON.stringify(bad));
  }
});

test("NC-046-W4 only the new endpoints are added; WordPress is decided by the owner on the web", () => {
  for (const path of ["/org/outbound/wordpress/prepare", `/org/outbound/${ID}/withdraw`, "/org/channels/wordpress"]) assert.ok(allowedPost(path), path);
  // ONE-049 adds /org/channels/facebook (see facebook049.test.mjs).
  for (const path of ["/org/channels", "/org/channels/other", `/org/outbound/${ID}/publish`, "/org/outbound/wordpress"]) {
    assert.equal(allowedPost(path), false, path);
  }
  assert.ok(allowedDelete("/org/channels/wordpress"));
  assert.equal(allowedDelete("/org/channels"), false);
  assert.ok(WEB_DECIDABLE.includes("outbound.wordpress"));
  const approvals = readFileSync(new URL("./app/approvals/page.js", import.meta.url), "utf8");
  assert.match(approvals, /r\.action_type === "outbound\.wordpress"/);
  assert.match(approvals, /p\.body/);
  const task = readFileSync(new URL("./app/tasks/[id]/page.js", import.meta.url), "utf8");
  assert.match(task, /admin \? <><Prepare row=\{row\} taskId=\{id\} \/><PrepareWordPress/);
  const channels = readFileSync(new URL("./app/channels/page.js", import.meta.url), "utf8");
  assert.match(channels, /type="password"/);
  assert.doesNotMatch(channels, /app_password\}/);
});

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { allowedPost } from "./app/lib/api.mjs";
import { SECTIONS, approveOk, approveRequest, morningView } from "./app/lib/morning.mjs";

const id = (n) => `00000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
const none = { total: 0, items: [] };
const body = (over = {}) => ({ posts: { ...none, with_app: 0 }, accept: none, requests: none, subtasks: none, others: 0, exceptions: 0, ...over });
const view = (over) => morningView({ status: 200, body: body(over) });
const form = (kind, ...ids) => { const f = new FormData(); f.set("kind", kind); ids.forEach((i) => f.append("id", i)); return f; };

test("NC-222-W1 the default tick comes from the API; a post links to the app and says why it failed", () => {
  const v = view({
    posts: { total: 1, with_app: 2, items: [{ id: id(1), title: "Bài A", app: "App Marketing", link: "https://m.example.com/bai/1", failed: "điểm SEO thấp", checked: false }] },
    accept: { total: 60, items: [{ id: id(2), title: "Gọi khách", result: "Đã gọi xong", by: "An", department_name: "Bán hàng", checked: true }, { id: id(3), title: "Dọn kho", result: "", checked: false }] },
  });
  const [posts, accept] = v.sections;
  assert.deepEqual([posts.items[0].checked, posts.items[0].open, posts.withApp], [false, "https://m.example.com/bai/1", 2]);
  assert.match(posts.items[0].warn, /điểm SEO thấp/);
  assert.deepEqual(accept.items.map((i) => [i.checked, i.body, i.warn]), [[true, "An: Đã gọi xong", ""], [false, "", "Chưa ghi kết quả"]]);
  assert.deepEqual([accept.more, v.total], [58, 61]);
});

test("NC-222-W2 empty lists, bad ids and unsafe links are dropped", () => {
  assert.equal(morningView({ status: 403 }), null);
  assert.deepEqual(view().sections, []);
  const [p] = view({ posts: { total: 2, items: [{ id: "x" }, { id: id(1), title: "B", link: "javascript:alert(1)" }] } }).sections;
  assert.deepEqual([p.items.length, p.items[0].open], [1, null]);
});

test("NC-222-W3 a request shows its Việc, the cancelled ones said", () => {
  const [r] = view({ requests: { total: 1, items: [{ id: id(1), title: "Y", works: [{ title: "A", done: true, result: "xong 3 bài" }, { title: "B", done: false }], checked: false }] } }).sections;
  assert.deepEqual([r.items[0].meta, r.items[0].works], ["1/2 việc xong", ["A: xong 3 bài", "B (đã hủy)"]]);
});

test("NC-222-W4 the form sends only ids of one known list to an allowed path", () => {
  for (const kind of Object.keys(SECTIONS)) {
    const [path, sent] = approveRequest(form(kind, id(1), id(2)));
    assert.ok(allowedPost(path));
    assert.deepEqual(sent, { kind, ids: [id(1), id(2)] });
  }
  for (const f of [form("posts"), form("others", id(1)), form("constructor", id(1)), form("posts", "x"), form("posts", id(1), id(1))]) assert.equal(approveRequest(f), null);
});

test("NC-222-W5 the notice tells when items stayed", () => {
  assert.deepEqual([approveOk({ done: 2, skipped: 0 }), approveOk({ done: 1, skipped: 1 }), approveOk({ done: 0, skipped: 2 }), approveOk(null)],
    ["morning_ok", "morning_some", "morning_none", "morning_none"]);
  const m = readFileSync("app/lib/messages.js", "utf8");
  for (const k of ["morning_ok", "morning_some", "morning_none", "morning_pick"]) assert.match(m, new RegExp(`  ${k}: "`));
});

test("NC-222-W6 the page and its cards return to it, and only the owner loads it", () => {
  const page = readFileSync("app/morning/page.js", "utf8");
  assert.match(page, /owner \? await Promise\.all\(\[load\("\/org\/morning"\), load\("\/org\/money-cards"\)\]\)/);
  assert.match(page, /back="morning"/);
  assert.match(readFileSync("app/actions/ai-staff/route.js", "utf8"), /morning: "\/morning"/);
});

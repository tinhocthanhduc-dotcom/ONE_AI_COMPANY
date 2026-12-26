import { test } from "node:test";
import assert from "node:assert/strict";
import { allowedPost } from "./app/lib/api.mjs";
import { navGroups } from "./app/lib/nav.mjs";
import { appAction, briefAction, SCOPES } from "./app/lib/apps.mjs";

const ID = "11111111-2222-4333-8444-555555555555";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) {
    if (Array.isArray(v)) v.forEach((x) => data.append(k, x));
    else data.set(k, v);
  }
  return data;
}

const good = { op: "create", app_id: ID, title: " Đẩy bán mực ", products: "Mực HP 12A", note: "", goal_inquiries: "20",
  goal_orders: "", budget: "500000", start_on: "2026-12-12", due_on: "2026-12-31" };

test("NC-121-W1 create a brief", () => {
  const [path, body, ok] = briefAction(form(good));
  assert.equal(path, "/org/app-briefs");
  assert.deepEqual(body, { app_id: ID, title: "Đẩy bán mực", products: "Mực HP 12A", note: "", goal_inquiries: 20,
    goal_orders: 0, budget_minor: 500000, start_on: "2026-12-12", due_on: "2026-12-31" });
  assert.equal(ok, "brief_created");
  assert.ok(allowedPost(path) && allowedPost(`/org/app-briefs/${ID}/send`) && allowedPost(`/org/app-briefs/${ID}/cancel`));
  assert.ok(!allowedPost(`/org/app-briefs/${ID}/accept`));
});

test("NC-121-W2 bad brief input refused before the API", () => {
  for (const bad of [{ app_id: "x" }, { title: "" }, { start_on: "2026-12-31", due_on: "2026-12-01" }, { due_on: "31/12" },
    { goal_inquiries: "-1" }, { goal_orders: "1.5" }, { budget: "abc" }, { goal_inquiries: "100001" }]) {
    assert.equal(briefAction(form({ ...good, ...bad })), null, JSON.stringify(bad));
  }
  assert.deepEqual(briefAction(form({ op: "send", brief_id: ID })), [`/org/app-briefs/${ID}/send`, {}, "brief_sent"]);
  assert.equal(briefAction(form({ op: "send", brief_id: "x" })), null);
  assert.equal(briefAction(form({ op: "other" })), null);
});

test("NC-121-W3 owner changes an app's scopes", () => {
  assert.deepEqual(Object.keys(SCOPES), ["tasks.write", "inquiries.read", "results.write", "briefs.read", "inquiries.write", "messages.send", "content.read", "reports.read", "reviews.write", "reviews.reply", "sends.log", "channels.public", "targets.read", "answers.read"]);
  assert.deepEqual(appAction(form({ op: "scopes", app_id: ID, scopes: ["briefs.read", "root", "briefs.read"] })),
    [`/org/apps/${ID}/scopes`, { scopes: ["briefs.read"] }, "app_scopes"]);
  assert.equal(appAction(form({ op: "scopes", app_id: ID, scopes: ["root"] })), null);
  assert.ok(allowedPost(`/org/apps/${ID}/scopes`));
});

test("NC-121-W4 menu: admin sees Giao việc cho app", () => {
  const hrefs = (role) => navGroups(role).flatMap((g) => g.items.map((i) => i.href));
  assert.ok(hrefs("admin").includes("/app-work"));
  assert.ok(!hrefs("viewer").includes("/app-work"));
});

test("NC-134-W1 product box suggests the organisation's product names", async () => {
  const { readFile } = await import("node:fs/promises");
  const page = await readFile(new URL("./app/app-work/page.js", import.meta.url), "utf8");
  assert.match(page, /<datalist id=\{PRODUCT_LIST\}>/);
  assert.match(page, /name="products"[^>]*list=\{PRODUCT_LIST\}/);
  assert.match(page, /products=\{products\}/);
});

test("NC-181-W1 labels for the app's state and ONE's verdict", async () => {
  const { BRIEF_APP_STATE, BRIEF_OUTCOME } = await import("./app/lib/apps.mjs");
  assert.deepEqual(Object.keys(BRIEF_APP_STATE), ["planning", "running", "paused", "ended", "reviewed"]);
  assert.deepEqual(Object.keys(BRIEF_OUTCOME), ["met", "partly", "missed", "no_goal", "not_taken"]);
});

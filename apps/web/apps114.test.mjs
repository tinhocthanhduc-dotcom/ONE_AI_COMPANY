import { test } from "node:test";
import assert from "node:assert/strict";
import { allowedPost } from "./app/lib/api.mjs";
import { navGroups } from "./app/lib/nav.mjs";
import { appAction, appLink, baseUrl, keyText } from "./app/lib/apps.mjs";

const ID = "11111111-2222-4333-8444-555555555555";

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) {
    if (Array.isArray(v)) v.forEach((x) => data.append(k, x));
    else data.set(k, v);
  }
  return data;
}

test("NC-114-W1 connect an app", () => {
  const [path, body, ok] = appAction(form({ op: "create", name: " App marketing ", department: "marketing",
    base_url: "https://marketing.example.com/", scopes: ["tasks.write", "inquiries.read", "tasks.write", "root"] }));
  assert.equal(path, "/org/apps");
  assert.deepEqual(body, { name: "App marketing", department: "marketing", base_url: "https://marketing.example.com",
    scopes: ["tasks.write", "inquiries.read"] });
  assert.equal(ok, "app_created");
  assert.ok(allowedPost(path) && allowedPost(`/org/apps/${ID}/revoke`));
});

test("NC-114-W2 bad input refused before the API", () => {
  const good = { op: "create", name: "App", department: "marketing", base_url: "https://a.example.com", scopes: ["tasks.write"] };
  for (const bad of [{ base_url: "javascript:alert(1)" }, { base_url: "https://a.example.com/x" }, { scopes: ["root"] },
    { department: "Bad Dept" }, { name: "" }]) {
    assert.equal(appAction(form({ ...good, ...bad })), null);
  }
  assert.equal(appAction(form({ op: "revoke", app_id: "nope" })), null);
  assert.deepEqual(appAction(form({ op: "revoke", app_id: ID })), [`/org/apps/${ID}/revoke`, {}, "app_revoked"]);
  assert.equal(appAction(form({ op: "other" })), null);
  assert.equal(baseUrl("http://10.0.0.5:8080/"), "http://10.0.0.5:8080");
});

test("NC-114-W3 only http(s) links from an app are shown", () => {
  assert.equal(appLink("https://m.example.com/khach-hang/1/bai/2"), "https://m.example.com/khach-hang/1/bai/2");
  for (const bad of ["javascript:alert(1)", "//evil.example", "data:text/html,x", "https://u:p@evil.example/", null, 5]) {
    assert.equal(appLink(bad), null);
  }
});

test("NC-114-W4 key text and owner-only menu", () => {
  const key = `one_app_${"a".repeat(43)}`;
  assert.match(keyText("App", key), new RegExp(`ONE_FEED_KEY=${key}`));
  const hrefs = (role) => navGroups(role).flatMap((g) => g.items.map((i) => i.href));
  assert.ok(hrefs("owner").includes("/apps"));
  assert.ok(!hrefs("admin").includes("/apps"));
});

test("NC-114-W5 key route: fileAction answers the key once, never cached; revoke is a formAction", async () => {
  const { readFileSync } = await import("node:fs");
  const key = readFileSync("app/downloads/app-key/route.js", "utf8");
  assert.match(key, /export const POST = fileAction\(/);
  assert.match(key, /"cache-control": "no-store"/);
  assert.equal(/request\.url|NextResponse\.redirect|fetch\(|withParam/.test(key), false);
  const revoke = readFileSync("app/actions/apps/route.js", "utf8");
  assert.match(revoke, /export const POST = formAction\(/);
  assert.match(revoke, /form\.get\("op"\) === "revoke"/);
});

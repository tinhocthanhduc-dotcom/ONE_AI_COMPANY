import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { activeHref, navGroups } from "./app/lib/nav.mjs";

const hrefs = (role, ledger = false) => navGroups(role, ledger).flatMap((g) => g.items.map((i) => i.href));

// The flat menu before ONE-074, per role: the grouped menu must show exactly the same links (plus "/").
// ONE-073 added "/cases" (Việc) and ONE-079 "/goals" (Mục tiêu & KPI) for admin/owner.
// ONE-186 added "/requests" (Yêu cầu giao phòng ban) for admin/owner.
// ONE-212 added "/team" (Đội AI hôm nay) for admin/owner. ONE-217 added "/health" (Sức khỏe hệ thống).
// ONE-231 added "/start" (Bắt đầu) for admin/owner.
// ONE-077: "/tasks/new" only for operator and up (POST /org/tasks is operator+).
// ONE-081: "/my" (Việc của tôi) for operator and up; "/staff" (Nhân viên) for admin/owner. ONE-082: "/brief".
const OLD_ALL = ["/tasks", "/approvals", "/agents", "/profile"];
const OLD_OPERATOR = [...OLD_ALL, "/tasks/new", "/my"];
const OLD_ADMIN = [...OLD_OPERATOR, "/start", "/costs", "/ask", "/metrics", "/effect", "/team", "/brief", "/board", "/requests", "/cases", "/goals", "/inquiries", "/quotes", "/orders", "/repurchase", "/prospects", "/reviews", "/ads", "/new-customers", "/revenue", "/contracts", "/restock", "/repairs", "/staff", "/sources", "/health", "/schedules", "/outbound", "/channels", "/content-plan", "/consents", "/support", "/app-work", "/messages", "/channel-board", "/action-plans"];
const OLD_LEDGER = ["/ledger", "/one-leads", "/einvoice"];

test("NC-074-01 grouped menu keeps the old visibility per role and ledger flag", () => {
  const same = (role, ledger, expected) => assert.deepEqual([...hrefs(role, ledger)].sort(), ["/", ...expected].sort(), `${role} ledger=${ledger}`);
  same("operator", false, OLD_OPERATOR);
  same("operator", true, OLD_OPERATOR);
  for (const role of ["viewer", undefined, "", "superadmin"]) {
    same(role, false, OLD_ALL);
    same(role, true, OLD_ALL); // the ledger flag alone never opens ONE's books
  }
  same("admin", false, OLD_ADMIN);
  same("admin", true, [...OLD_ADMIN, ...OLD_LEDGER]);
  same("owner", false, [...OLD_ADMIN, "/apps", "/setup", "/ai-staff", "/morning"]); // ONE-114: App kết nối; ONE-139: AI làm thay (both owner only)
  same("owner", true, [...OLD_ADMIN, ...OLD_LEDGER, "/apps", "/setup", "/ai-staff", "/morning"]);
  // No empty group headings for a viewer.
  for (const g of navGroups("viewer")) assert.ok(g.items.length > 0, g.title);
});

test("NC-074-02 current menu item: longest matching path, '/' only for itself", () => {
  const all = hrefs("owner", true);
  assert.equal(activeHref("/tasks/new", all), "/tasks/new");
  assert.equal(activeHref("/tasks/3e18aa97-3a6a-40eb-8343-0e7a1f2d6b23", all), "/tasks");
  assert.equal(activeHref("/tasks", all), "/tasks");
  assert.equal(activeHref("/", all), "/");
  assert.equal(activeHref("/tasksx", all), null);
  assert.equal(activeHref("/login", all), null);
});

test("NC-074-03 shell: shared stylesheet and local fonts, no third-party origins", () => {
  const layout = readFileSync("app/layout.js", "utf8");
  assert.match(layout, /import "\.\/globals\.css";/);
  assert.match(layout, /@fontsource\/be-vietnam-pro\/vietnamese-400\.css/);
  const css = readFileSync("app/globals.css", "utf8");
  assert.doesNotMatch(css, /https?:\/\/|@import/); // CSP: style-src/font-src 'self'
  const nav = readFileSync("app/lib/messages.js", "utf8");
  assert.match(nav, /<form method="post" action="\/auth\/logout"/);
  assert.doesNotMatch(nav, /dangerouslySetInnerHTML/);
  const links = readFileSync("app/lib/NavLinks.js", "utf8");
  assert.match(links, /^"use client";/);
  assert.doesNotMatch(links, /dangerouslySetInnerHTML/);
});

test("NC-094-01 sales menu is generic: no recurring ink page, consents under Marketing, care under Khách hàng", () => {
  const groups = navGroups("owner", false);
  const of = (title) => (groups.find((g) => g.title === title)?.items || []).map((i) => i.href);
  assert.ok(!groups.flatMap((g) => g.items).some((i) => i.href === "/plans"));
  // ONE-116: Kinh doanh = question → quote → order → contract → revenue; won customers under Khách hàng.
  assert.deepEqual(of("Kinh doanh"), ["/inquiries", "/quotes", "/orders", "/contracts", "/restock", "/repairs", "/revenue"]);
  assert.deepEqual(of("Khách hàng"), ["/repurchase", "/new-customers", "/support", "/reviews", "/messages"]);
  assert.deepEqual(of("Marketing").slice(0, 3), ["/channel-board", "/prospects", "/ads"]);  // ONE-162 board first
  assert.ok(of("Marketing").includes("/consents"));
});

test("NC-135-01 menu groups in working order; each page in exactly one group; groups fold, daily ones open", () => {
  const groups = navGroups("owner", true);
  assert.deepEqual(groups.map((g) => g.title), ["Điều hành", "Việc & duyệt", "Kinh doanh", "Khách hàng", "Marketing", "Agent & app", "Công ty ONE", "Thiết lập"]);
  const of = (title) => groups.find((g) => g.title === title).items.map((i) => i.href);
  assert.deepEqual(of("Điều hành"), ["/", "/ask", "/team", "/brief", "/board", "/goals", "/metrics", "/effect"]);
  assert.deepEqual(of("Việc & duyệt"), ["/morning", "/action-plans", "/my", "/requests", "/cases", "/approvals", "/ai-staff", "/outbound"]);
  assert.deepEqual(of("Agent & app"), ["/tasks/new", "/tasks", "/agents", "/schedules", "/app-work", "/costs"]);
  assert.deepEqual(of("Thiết lập"), ["/start", "/profile", "/staff", "/sources", "/health", "/apps", "/setup"]);
  const all = groups.flatMap((g) => g.items.map((i) => i.href));
  assert.equal(new Set(all).size, all.length);
  assert.deepEqual(groups.filter((g) => g.open).map((g) => g.title), ["Điều hành", "Việc & duyệt"]);
  for (const g of groups) assert.ok(g.icon, g.title);
  const links = readFileSync("app/lib/NavLinks.js", "utf8");
  assert.match(links, /<details className="nav-group"[^>]*open=\{g\.open \|\| here\}/); // current page's group always open
  assert.match(links, /aria-hidden="true"/); // icons are decoration only
});

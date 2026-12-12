import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { FLOWS, centerScroll, flowFor } from "./app/lib/flows.mjs";
import { navGroups } from "./app/lib/nav.mjs";

const hrefs = (role, ledger = false) => navGroups(role, ledger).flatMap((g) => g.items.map((i) => i.href));

test("NC-UI-01 every flow step is a menu page, a page sits in one flow at most", () => {
  const all = new Set(hrefs("owner", true));
  const seen = new Set();
  for (const f of FLOWS) {
    for (const [href] of f.steps) {
      assert.ok(all.has(href), href);
      assert.ok(!seen.has(href), `${href} in two flows`);
      seen.add(href);
    }
  }
});

test("NC-UI-02 sales flow: current step, next step, sub-pages and the last step", () => {
  const owner = hrefs("owner");
  const f = flowFor("/quotes", owner);
  assert.equal(f.title, "Kinh doanh");
  assert.deepEqual(f.steps.map((s) => s.href), ["/inquiries", "/quotes", "/orders", "/contracts", "/revenue"]);
  assert.deepEqual(f.steps.filter((s) => s.current).map((s) => s.href), ["/quotes"]);
  assert.equal(f.next.href, "/orders");
  assert.equal(flowFor("/revenue", owner).next, null);
  assert.equal(flowFor("/tasks/3e18aa97-3a6a-40eb-8343-0e7a1f2d6b23", owner).steps.find((s) => s.current).href, "/tasks");
  assert.equal(flowFor("/tasks/new", owner).next.href, "/tasks");
  for (const p of ["/", "/profile", "/login", "/inquiriesx", undefined]) assert.equal(flowFor(p, owner), null, String(p));
});

test("NC-UI-03 a role only sees steps its menu shows; under two steps no bar", () => {
  const operator = hrefs("operator");
  assert.equal(flowFor("/inquiries", operator), null); // admin pages are not in an operator's menu
  const f = flowFor("/tasks", operator);
  assert.deepEqual(f.steps.map((s) => s.href), ["/tasks/new", "/tasks", "/approvals"]);
  const viewer = flowFor("/tasks", hrefs("viewer"));
  assert.deepEqual(viewer.steps.map((s) => s.href), ["/tasks", "/approvals"]); // no "Giao việc" for a viewer
  assert.equal(flowFor("/quotes", []), null);
});

test("NC-UI-04 frame: the flow bar comes with the menu; shared head and panels on the reworked pages", () => {
  const nav = readFileSync("app/lib/messages.js", "utf8");
  assert.match(nav, /<FlowBar hrefs=\{groups\.flatMap/);
  const bar = readFileSync("app/lib/FlowBar.js", "utf8");
  assert.match(bar, /^"use client";/);
  assert.doesNotMatch(bar, /dangerouslySetInnerHTML/);
  for (const page of ["orders", "contracts", "revenue", "metrics", "new-customers", "support", "reviews"]) {
    const src = readFileSync(`app/${page}/page.js`, "utf8");
    assert.match(src, /<PageHead title=/, page);
    assert.ok((src.match(/<h1>/g) || []).length <= 1, page); // a plain h1 only in the admin-only early return
  }
});

test("NC-UI-05 every menu page starts with the shared head; titles match the menu", () => {
  const pages = { prospects: "Tìm khách quanh đây", ads: "Quảng cáo Google", channels: "Kênh đăng bài", consents: "Sổ đồng ý nhận tin",
    outbound: "Thư và bài chờ gửi", agents: "Đội agent", schedules: "Lịch chạy tự động", cases: "Tất cả việc", goals: "Mục tiêu & KPI",
    board: "Bảng tuần", my: "Việc của tôi", profile: "Hồ sơ doanh nghiệp", sources: "Nguồn dữ liệu", staff: "Nhân viên",
    costs: "Chi phí AI", apps: "App kết nối", setup: "Chính sách & ngân sách", ledger: "Sổ cái ONE", "one-leads": "Khách tiềm năng ONE",
    einvoice: "Hóa đơn điện tử", tasks: "Việc đã giao" };
  const labels = new Map(navGroups("owner", true).flatMap((g) => g.items.map((i) => [i.href, i.label])));
  for (const [page, title] of Object.entries(pages)) {
    const src = readFileSync(`app/${page}/page.js`, "utf8");
    assert.match(src, new RegExp(`<PageHead title="${title}"`), page);
    assert.equal(labels.get(`/${page}`), title, page);
  }
  assert.match(readFileSync("app/inquiries/page.js", "utf8"), /<PageHead title="Khách hỏi"/);
  assert.match(readFileSync("app/lib/SalesFunnel.js", "utf8"), /<PageHead title=\{f\.title\}/);
  for (const page of ["content-plan", "approvals", "brief"]) assert.match(readFileSync(`app/${page}/page.js`, "utf8"), /<PageHead title=\{/, page);
});

test("NC-UI-06 flow bar never scrolls the page: only the step list's scrollLeft (review #280 M1)", () => {
  const bar = readFileSync("app/lib/FlowBar.js", "utf8");
  assert.doesNotMatch(bar, /scrollIntoView|window\.scroll|scrollTo\(/);
  assert.match(bar, /ol\.scrollLeft = left/);
  assert.equal(centerScroll(400, 380, 300, 80), null); // fits: nothing to move
  assert.equal(centerScroll(300, 700, 300, 100), 200); // centre the step
  assert.equal(centerScroll(300, 700, 20, 80), 0); // first step: stay at the start
  assert.equal(centerScroll(300, 700, 650, 50), 400); // last step: stop at the end
  assert.equal(centerScroll(300, NaN, 0, 0), null);
});

test("NC-UI-07 long pages: blocks are sections (panel look), add-source forms fold away", () => {
  const css = readFileSync("app/globals.css", "utf8");
  assert.match(css, /main:has\(> nav\.side\) > section:not\(\.panel\)/);
  const sources = readFileSync("app/sources/page.js", "utf8");
  assert.equal((sources.match(/<details className="panel add-source">/g) || []).length, 9);
  assert.doesNotMatch(sources, /<h2>Thêm nguồn/);
  for (const page of ["ledger", "board", "channels", "einvoice", "staff", "goals", "consents", "setup", "costs", "ads", "brief"]) {
    const src = readFileSync(`app/${page}/page.js`, "utf8");
    assert.ok((src.match(/<section>/g) || []).length >= 1, page);
  }
});

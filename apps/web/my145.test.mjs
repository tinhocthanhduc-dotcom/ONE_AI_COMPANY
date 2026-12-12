// ONE-145: Việc của tôi grouped by deadline, tabs and kind chips (mẫu anh duyệt 12/12).
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dueText, groupOf, kindLabel, pickView, telHref, viewHref } from "./app/lib/mycases.mjs";

// 12/12/2026 19:00 giờ VN
const NOW = Date.parse("2026-12-12T12:00:00Z");
const c = (o) => ({ id: o.id || "x", status: "open", accepted: true, ...o });

test("NC-145-01 groups: overdue first, then due today (VN day), then new, then later", () => {
  assert.equal(groupOf(c({ step_due_at: "2026-12-11T02:00:00Z" }), NOW), "over");
  assert.equal(groupOf(c({ overdue: true, step_due_at: null }), NOW), "over");
  assert.equal(groupOf(c({ step_due_at: "2026-12-12T16:59:00Z" }), NOW), "today"); // 23:59 VN
  assert.equal(groupOf(c({ step_due_at: "2026-12-12T17:00:00Z", accepted: false }), NOW), "new"); // 00:00 VN 13/12
  assert.equal(groupOf(c({ step_due_at: "2026-12-12T17:00:00Z" }), NOW), "later");
  assert.equal(groupOf(c({ step_due_at: null }), NOW), "later");
});

test("NC-145-02 deadline in words", () => {
  assert.equal(dueText(c({ step_due_at: "2026-12-10T11:00:00Z" }), NOW), "Quá hạn 2 ngày");
  assert.equal(dueText(c({ step_due_at: "2026-12-12T09:00:00Z" }), NOW), "Quá hạn 3 giờ");
  assert.equal(dueText(c({ step_due_at: "2026-12-12T14:30:00Z" }), NOW), "Còn 2 giờ");
  assert.equal(dueText(c({ step_due_at: "2026-12-12T12:20:00Z" }), NOW), "Còn 20 phút");
  assert.equal(dueText(c({ step_due_at: "2026-12-14T02:57:00Z" }), NOW), "Hạn 14/12 09:57");
  assert.equal(dueText(c({ step_due_at: null }), NOW), "Không có hạn");
});

test("NC-145-03 tabs and kinds: default to urgent work, unknown values fall back", () => {
  const open = [
    c({ id: "a", process_key: "collect", step_due_at: "2026-12-11T02:00:00Z" }),
    c({ id: "b", process_key: "inquiry", step_due_at: "2026-12-12T14:00:00Z" }),
    c({ id: "d", process_key: "inquiry", accepted: false, step_due_at: "2026-12-14T02:00:00Z" }),
    c({ id: "e", process_key: "review_ask", step_due_at: "2026-12-15T02:00:00Z" }),
  ];
  let v = pickView(open, "", "", NOW);
  assert.equal(v.tab, "now");
  assert.deepEqual(v.counts, { now: 2, new: 1, later: 1, all: 4 });
  assert.deepEqual(v.groups.map((g) => g.key), ["over", "today"]);
  v = pickView(open, "all", "inquiry", NOW);
  assert.deepEqual(v.groups.flatMap((g) => g.cases.map((x) => x.id)), ["b", "d"]);
  v = pickView(open, "khong-co", "'><script>", NOW);
  assert.equal(v.tab, "now");
  assert.equal(v.kind, "");
  // nothing urgent: open on "Tất cả"
  v = pickView(open.slice(2), undefined, undefined, NOW);
  assert.equal(v.tab, "all");
  assert.equal(kindLabel({ process_key: "collect" }), "Thu nợ");
  assert.equal(kindLabel({ process_key: "xyz", process_title: "Quy trình X" }), "Quy trình X");
});

test("NC-145-04 links: only known params, tel only for phone numbers", () => {
  assert.equal(viewHref("now", ""), "/my?xem=now");
  assert.equal(viewHref("all", "inquiry"), "/my?xem=all&loai=inquiry");
  assert.equal(telHref("0888 799 559"), "tel:0888799559");
  assert.equal(telHref("javascript:alert(1)"), "");
  assert.equal(telHref(""), "");
});

test("NC-145-05 page: tabs, kind chips, groups, side column", () => {
  const my = readFileSync(new URL("./app/my/page.js", import.meta.url), "utf8");
  assert.match(my, /pickView\(open, one\(params\?\.xem\), one\(params\?\.loai\), now\)/);
  assert.match(my, /<nav className="my-tabs" aria-label="Xem việc theo hạn">/);
  assert.match(my, /aria-current=\{view\.tab === t\.key \? "page" : undefined\}/);
  assert.match(my, /<nav className="chips filter" aria-label="Loại việc">/);
  assert.match(my, /<aside className="my-side"/);
  assert.match(my, /<MyTargets plan=\{plan\} \/>/);
  assert.match(my, /href=\{telHref\(p\)\}/);
});

test("NC-145-06 title drops the kind already shown on the pill", async () => {
  const { shortTitle } = await import("./app/lib/mycases.mjs");
  assert.equal(shortTitle({ process_key: "collect", title: "Thu nợ: Công ty A 1.000 đ" }), "Công ty A 1.000 đ");
  assert.equal(shortTitle({ process_key: "repurchase", title: "Mời mua lại: Trường B" }), "Mời mua lại: Trường B");
  assert.equal(shortTitle({ process_key: "inquiry", title: "Khách hỏi: " }), "Khách hỏi: ");
});

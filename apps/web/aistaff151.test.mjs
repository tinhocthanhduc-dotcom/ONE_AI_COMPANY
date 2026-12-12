// ONE-151: AI làm thay in four parts (mẫu anh duyệt 12/12).
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { draftKind, partHref, pickKind, pickPart } from "./app/lib/aistaffview.mjs";
import { dueText } from "./app/lib/mycases.mjs";

const NOW = Date.parse("2026-12-12T12:00:00Z");

test("NC-151-01 part: ?xem= when known, else messages, then calls", () => {
  assert.equal(pickPart("auto", { drafts: 3, calls: 0 }), "auto");
  assert.equal(pickPart("x'><", { drafts: 3, calls: 1 }), "drafts");
  assert.equal(pickPart("", { drafts: 0, calls: 2 }), "calls");
  assert.equal(pickPart(undefined, { drafts: 0, calls: 0 }), "drafts");
  assert.equal(partHref("drafts", "collect"), "/ai-staff?xem=drafts&loai=collect");
});

test("NC-151-02 message kinds from the template key; unknown ?loai= shows all", () => {
  const ds = [{ template: "collect.remind1" }, { template: "collect.call_msg" }, { template: "repurchase.contact" }, { template: 5 }];
  assert.deepEqual(ds.map(draftKind), ["collect", "collect", "repurchase", "other"]);
  let v = pickKind(ds, "collect");
  assert.equal(v.kind, "collect");
  assert.equal(v.shown.length, 2);
  v = pickKind(ds, "constructor");
  assert.equal(v.kind, "");
  assert.equal(v.shown.length, 4);
});

test("NC-151-03 a reminded case with a new deadline says both", () => {
  assert.equal(dueText({ overdue: true, step_due_at: "2026-12-13T17:00:00Z" }, NOW), "Quá hạn · hạn mới 14/12 00:00");
  assert.equal(dueText({ overdue: false, step_due_at: "2026-12-13T17:00:00Z" }, NOW), "Hạn 14/12 00:00");
});

test("NC-151-04 page: tabs, one message short, per-message Đã gửi, the rest under Khác", () => {
  const page = readFileSync("app/ai-staff/page.js", "utf8");
  assert.match(page, /pickPart\(one\(params\?\.xem\), counts\)/);
  assert.match(page, /<nav className="my-tabs" aria-label="Phần của trang">/);
  assert.match(page, /<p className="draft-preview">/);
  assert.match(page, /form=\{`sent-\$\{d\.id\}`\}/);
  assert.match(page, /<Hidden id=\{`sent-\$\{d\.id\}`\} op="decide"><input type="hidden" name="decision" value="sent" \/><input type="hidden" name="id" value=\{d\.id\} \/>/);
  assert.match(page, /<details className="more">\s*<summary className="btn btn-quiet">Khác<\/summary>\s*<div className="more-list">\s*<button type="submit" form=\{`redraft-/);
  assert.match(readFileSync("app/lib/CopyButton.js", "utf8"), /className = "btn btn-quiet"/);
});

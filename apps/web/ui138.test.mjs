import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { ROLE_LABELS } from "./app/lib/forms.mjs";
import { vnShort } from "./app/lib/home.mjs";
import { FLOWS } from "./app/lib/flows.mjs";

const read = (f) => readFileSync(f, "utf8");

test("NC-138-01 approvals: empty detail lines hidden, 'Duyệt =' help folded", () => {
  const src = read("app/approvals/page.js");
  assert.match(src, /function Item\(\{ label, value, strong = false \}\) \{\n  const v = text\(value\);\n  if \(!v\) return null;/);
  assert.match(src, /<Item label="Giao cho" value=\{ROLE_LABELS\[p\.role_key\] \|\| p\.role_key\} \/>/);
  assert.match(src, /<Item label="Đường dẫn" value=\{p\.slug\} \/>/);
  assert.doesNotMatch(src, /<li>(Giao cho|Mô tả|Ưu tiên|Đường dẫn): \{text/);
  assert.doesNotMatch(src, /<p><small>Duyệt = /);
  assert.equal((src.match(/<Help>Duyệt = /g) || []).length, 6); // ONE-149: + autonomy.rule
  assert.match(src, /<summary>Duyệt nghĩa là gì\?<\/summary>/);
  assert.doesNotMatch(src, /<pre className="content-box">\{text\(p\.(body|message)\)\}<\/pre>/);
});

test("NC-138-02 quick actions sit in one row; inquiries setup note is plain words", () => {
  const my = read("app/my/page.js");
  assert.match(my, /<div className="quick-actions">\s*<InquiryForm back="\/my" \/>\s*<details className="quick">/);
  assert.match(read("app/lib/inquiryviews.js"), /<details className="quick">\s*<summary className="btn">Ghi khách hỏi<\/summary>/);
  const inq = read("app/inquiries/page.js");
  assert.match(inq, /<summary className="btn btn-quiet">Cách hoạt động<\/summary>/);
  assert.match(inq, /<p className="note-warn">Chưa ghép được khách hỏi với đơn hàng: máy chủ chưa bật ghép theo SĐT\/MST\./);
  assert.doesNotMatch(inq, /role="alert">Chưa ghép được đơn/);
});

test("NC-138-03 agent names are Vietnamese; home times use the shared format", () => {
  assert.deepEqual(ROLE_LABELS, { research: "Nghiên cứu", ceo: "CEO", finance: "Tài chính", auditor: "Kiểm soát", sales: "Bán hàng", marketing: "Marketing",
    operations: "Kho", strategy: "Chiến lược", product: "Sản phẩm", engineering: "Kỹ thuật", customer_care: "Chăm sóc khách" });
  assert.doesNotMatch(read("app/lib/taskform.mjs"), /name: "(Sales|Finance|Auditor|Strategy|Product|Engineering|Research|Operations \(kho\))"/);
  assert.equal(vnShort("2026-12-09T14:05:00Z"), "21:05 9/12/26");
});

test("NC-138-04 one control per job: chips for period/view filters, one chevron, flow named for its steps", () => {
  for (const f of ["app/orders/page.js", "app/cases/page.js", "app/brief/page.js"]) {
    const src = read(f);
    assert.match(src, /className="chips filter"/, f);
    assert.doesNotMatch(src, /\{i \? " · " : ""\}\{[^}]*\? <strong>/, f);
  }
  assert.match(read("app/orders/page.js"), /className="inline filter-form"/);
  const css = read("app/globals.css");
  assert.match(css, /details > summary:not\(\.btn\):not\(\.nav-group-title\)::-webkit-details-marker \{ display: none; \}/);
  assert.match(css, /details\[open\] > summary:not\(\.btn\):not\(\.nav-group-title\)::before \{ transform: rotate\(45deg\); \}/);
  assert.equal(FLOWS.find((f) => f.key === "work").title, "Agent làm, chủ duyệt");
});

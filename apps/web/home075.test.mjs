import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { approvalLine, budgetPercent, greeting, vnDateLine, vnShort } from "./app/lib/home.mjs";

test("NC-075-01 approval line: kind label, short title, hidden payload stays hidden", () => {
  assert.deepEqual(approvalLine({ action_type: "outbound.email", action_payload: { hidden: true, subject: "bí mật", to: "a@b.vn" } }),
    { kind: "Email gửi khách", title: "Nội dung chỉ admin/owner xem được" });
  const e = approvalLine({ action_type: "outbound.email", action_payload: { subject: "Nhắc  mực\nHP 107A", to: "a@b.vn", body: "x" } });
  assert.equal(e.title, "Nhắc mực HP 107A");
  assert.equal(e.to, "a@b.vn");
  assert.equal(approvalLine({ action_type: "ceo.subtask", action_payload: { title: "Kiểm công nợ" } }).kind, "Việc con CEO đề xuất");
  assert.equal(approvalLine({ action_type: "x.unknown", action_payload: null }).title, "Yêu cầu duyệt");
  assert.equal(approvalLine({ action_type: "outbound.wordpress", action_payload: { title: "a".repeat(500) } }).title.length, 120);
  assert.equal(typeof approvalLine({ action_payload: { title: { nested: "<b>" } } }).title, "string");
});

test("NC-075-02 dates and numbers", () => {
  assert.equal(vnShort("2026-12-09T14:05:00Z"), "21:05 9/12/26"); // ONE-138: shared format
  assert.equal(vnShort("not a date"), "");
  assert.equal(vnShort(null), "");
  assert.equal(vnDateLine(new Date("2026-12-09T14:05:00Z")), "Thứ Tư, 09/12/2026");
  assert.equal(vnDateLine(new Date("2026-12-09T17:30:00Z")), "Thứ Năm, 10/12/2026");
  assert.equal(greeting(0), "Hôm nay không có việc nào chờ duyệt");
  assert.equal(greeting(4), "Hôm nay có 4 việc chờ duyệt");
  assert.equal(greeting(undefined), "Hôm nay");
  assert.equal(budgetPercent({ costs: { month_used_percent: 23 } }), 23);
  assert.equal(budgetPercent({ costs: { month_used_percent: null } }), null);
  assert.equal(budgetPercent({ costs: { month_used_percent: "50" } }), null);
  assert.equal(budgetPercent(null), null);
});

test("NC-075-03 home page: signed-out status page kept, board only for admin/owner, newest tasks", () => {
  const page = readFileSync("app/page.js", "utf8");
  assert.match(page, /if \(!\(await cookies\(\)\)\.get\(SESSION_COOKIE\)\?\.value\)/);
  assert.match(page, /"Đang phản hồi"/); // CI compose and the healthcheck read the signed-out page
  assert.match(page, /"Không kết nối được hoặc phản hồi không hợp lệ"/);
  assert.match(page, /admin \? load\("\/org\/board\/weekly"\) : Promise\.resolve\(null\)/);
  assert.match(page, /load\("\/org\/tasks\?limit=8&order=desc"\)/);
  assert.doesNotMatch(page, /dangerouslySetInnerHTML/);
  assert.match(readFileSync("app/tasks/page.js", "utf8"), /load\("\/org\/tasks\?limit=100&order=desc"\)/);
});

test("NC-075-04 viewer sees no approve/give-task buttons; phone login keeps its padding", () => {
  const page = readFileSync("app/page.js", "utf8");
  assert.match(page, /const canGive = admin \|\| role === "operator";/);
  assert.match(page, /\{canGive \? <Link href="\/tasks\/new"/);
  assert.match(page, /\{admin \? "Xem và duyệt" : "Xem"\}/);
  assert.match(page, /admin \? "Agent xong trong 7 ngày" : `Đã xong trong/);
  const css = readFileSync("app/globals.css", "utf8");
  assert.match(css, /main\.login \{ margin: 24px 16px; padding: 24px 20px; \}/);
  assert.doesNotMatch(css, /main,\s*main:has\(/);
});

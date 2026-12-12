import assert from "node:assert/strict";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";
import { vnDate, vnDateTime } from "./app/lib/datetime.mjs";

const files = (dir) => readdirSync(dir).flatMap((n) => {
  const p = join(dir, n);
  return statSync(p).isDirectory() ? files(p) : /\.(m?js)$/.test(n) ? [p] : [];
});

test("NC-136-01 one shared Vietnam-time formatter; pages do not define their own", () => {
  assert.equal(vnDateTime("2026-12-12T07:05:00Z"), "14:05 12/12/26");
  assert.equal(vnDate("2026-12-11T18:30:00Z"), "12/12/2026"); // already the next day in Vietnam
  assert.equal(vnDateTime(new Date("2026-01-02T00:00:00Z")), "07:00 2/1/26");
  for (const bad of [null, undefined, "", "không phải ngày", 123, {}]) {
    assert.equal(vnDateTime(bad), "");
    assert.equal(vnDate(bad), "");
  }
  for (const f of files("app")) {
    if (f.endsWith("datetime.mjs")) continue;
    const src = readFileSync(f, "utf8");
    assert.doesNotMatch(src, /toLocale(Date)?String\("vi-VN", \{ timeZone/, f);
    assert.doesNotMatch(src, /^function (vn|vnShort)\(/m, f); // vnTime in cases/support parses form input, not display
  }
});

test("NC-136-02 channel setup folds away once connected; phone menu keeps only the current group open", () => {
  const ch = readFileSync("app/channels/page.js", "utf8");
  for (const v of ["form", "wp", "fb", "brevo"]) assert.match(ch, new RegExp(`<details className="connect" open=\\{!${v}\\}>`), v);
  assert.doesNotMatch(ch, /<h3>\{(wp|fb|brevo) \? "Thay kết nối"/);
  const nav = readFileSync("app/lib/NavLinks.js", "utf8");
  assert.match(nav, /matchMedia\("\(max-width: 900px\)"\)/);
  assert.match(nav, /data-daily=\{g\.open \? "" : undefined\}/);
});

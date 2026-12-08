import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { BRAND_NAME } from "./app/lib/brand.mjs";

const read = (p) => readFileSync(new URL(p, import.meta.url), "utf8");

test("display name is Office AI ONE", () => {
  assert.equal(BRAND_NAME, "Office AI ONE");
});

test("title, header, home and login use the display name", () => {
  const layout = read("./app/layout.js");
  assert.match(layout, /metadata = \{ title: BRAND_NAME \}/);
  assert.match(layout, /<header><Link href="\/"><strong>\{BRAND_NAME\}<\/strong><\/Link><\/header>/);
  assert.match(read("./app/page.js"), /<h1>\{BRAND_NAME\}<\/h1>/);
  assert.match(read("./app/login/page.js"), /<h1>Đăng nhập \{BRAND_NAME\}<\/h1>/);
});

test("old display name is gone from the web app", () => {
  for (const p of ["./app/layout.js", "./app/page.js", "./app/login/page.js"]) {
    assert.doesNotMatch(read(p), /ONE AI COMPANY|Đăng nhập ONE</);
  }
});

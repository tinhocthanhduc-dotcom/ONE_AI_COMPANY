import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { MAX_DECIDE, prechecked, zaloManyLabel } from "./app/lib/aistaff.mjs";

const held = (d) => d.zalo === "queued" || d.zalo === "claimed";

test("200_01 Chọn tất cả: đếm đúng số tin được đánh dấu sẵn", () => {
  const list = [{ zalo: null }, { zalo: "queued" }, { zalo: "failed" }, { zalo: "claimed" }];
  assert.equal(prechecked(list, true, held), 2);
  assert.equal(prechecked(list, false, held), 0);
  const many = Array.from({ length: MAX_DECIDE + 7 }, () => ({ zalo: null }));
  assert.equal(prechecked(many, true, held), MAX_DECIDE);
  assert.equal(prechecked(null, true, held), 0);
});

test("200_02 nút Gửi qua Zalo ghi số tin khi trang đã chọn sẵn", () => {
  assert.equal(zaloManyLabel(3), "Gửi qua Zalo 3 tin đã chọn");
  assert.equal(zaloManyLabel(0), "Gửi qua Zalo các tin đã chọn");
  assert.equal(zaloManyLabel(undefined), "Gửi qua Zalo các tin đã chọn");
});

test("200_03 trang nói rõ gửi chữ đã lưu, nút dùng nhãn có số tin", () => {
  const page = readFileSync(new URL("./app/ai-staff/page.js", import.meta.url), "utf8");
  assert.match(page, /zaloManyLabel\(prechecked\(shown, all, inApp\)\)/);
  assert.match(page, /chưa bấm Lưu bản sửa sẽ không được gửi/);
});

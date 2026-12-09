import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { allowedPost } from "./app/lib/api.mjs";
import { OPS, importRows, MAX_IMPORT } from "./app/lib/consents.mjs";

const ID = "3e18aa97-3a6a-40eb-8343-0e7a1f2d6b23";
const BASE = { channel: "email", source: "form", consent_on: "2026-12-01", evidence: "Phiếu số 15" };

function form(values) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  return data;
}

test("NC-052-W1 consent forms build only allowed paths and require evidence", () => {
  const add = OPS.add(form({ ...BASE, address: " an@example.invalid ", label: "" }));
  assert.deepEqual(add, ["/org/consents", { ...BASE, address: "an@example.invalid", label: "" }, "consent_added"]);
  const imp = OPS.import(form({ ...BASE, rows: "a@example.invalid, Anh A\n\nb@example.invalid;Chị B\t" }));
  assert.deepEqual(imp[1].rows, [{ address: "a@example.invalid", label: "Anh A" }, { address: "b@example.invalid", label: "Chị B" }]);
  for (const built of [add, imp, OPS.withdraw(form({ id: ID })), OPS.erase(form({ id: ID, confirm: "XOA" }))]) {
    assert.ok(built);
    assert.ok(allowedPost(built[0]), built[0]);
  }
  assert.equal(OPS.add(form({ ...BASE, address: "a@example.invalid", evidence: "  " })), null);
  assert.equal(OPS.add(form({ ...BASE, address: "a@example.invalid", source: "bought" })), null);
  assert.equal(OPS.add(form({ ...BASE, address: "a@example.invalid", channel: "zalo" })), null);
  assert.equal(OPS.erase(form({ id: ID, confirm: "xoa" })), null);
  assert.equal(OPS.withdraw(form({ id: "../x" })), null);
  assert.equal(importRows(Array.from({ length: MAX_IMPORT + 1 }, (_, i) => `x${i}@example.invalid`).join("\n")), null);
  assert.equal(importRows("\n \n"), null);
  assert.ok(!allowedPost(`/org/consents/${ID}/grant`));
  assert.ok(!allowedPost(`/unsubscribe/${ID}/${ID}/abc`));
});

test("NC-052-W2 consent page: admin/owner only, masked addresses, erase owner-only, text only", () => {
  const page = readFileSync("app/consents/page.js", "utf8");
  assert.match(page, /if \(role !== "admin" && role !== "owner"\) \{/);
  assert.match(page, /\{owner && !c\.erased_at \? \(/);
  assert.match(page, /text\(c\.address_hint\)/);
  assert.doesNotMatch(page, /address_sealed|dangerouslySetInnerHTML/);
  assert.match(page, /Luật Bảo vệ dữ liệu cá nhân 91\/2025/);
});

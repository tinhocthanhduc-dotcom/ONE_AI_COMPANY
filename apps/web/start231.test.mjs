// ONE-231: the start page: files, one shop form, switches.
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { allowedPost, allowedUpload, apiUpload } from "./app/lib/api.mjs";
import { navGroups } from "./app/lib/nav.mjs";
import { FILES, TEMPLATES, missingParam, missingView, pageView, sampleFile, startAction } from "./app/lib/start.mjs";

const form = (o) => { const f = new FormData(); for (const [k, v] of Object.entries(o)) f.set(k, v); return f; };
const view = (entities, processes = []) => pageView({ status: 200, body: { entities, processes } });

test("NC-231-21 the page says what is loaded, what is missing and what a switch would open", () => {
  const v = view([
    { entity: "orders", sources: [{ kind: "xlsx_upload", run: "succeeded", rows_written: 12, rows_skipped: 1, missing: ["customer_external_id", "x"], columns: { total: "Khách cần trả", x: "y" } }] },
    { entity: "customers", sources: [{ kind: "kiotviet", run: "queued", missing: [] }] },
    { entity: "products", sources: [{ kind: "xlsx_upload", run: "failed" }] },
  ], [{ key: "collect", enabled: false, would_open: 3 }, { key: "repurchase", enabled: true, would_open: null }, { key: "x" }]);
  const by = Object.fromEntries(v.files.map((f) => [f.key, f]));
  assert.deepEqual(by.orders.lines, ["File, đã đọc: 12 dòng, bỏ qua 1"]);
  assert.deepEqual(by.orders.missing, ["Mã khách"]);
  assert.deepEqual([by.orders.columns, by.customers.columns], [["Khách cần trả → Tổng tiền"], []]);
  assert.deepEqual([by.customers.canUpload, by.orders.canUpload, by.inventory.canUpload], [false, true, true]);
  assert.deepEqual([by.products.failed, v.reading, v.empty], [true, true, false]);
  assert.deepEqual(v.shops, ["KiotViet"]);
  assert.deepEqual(v.processes.map((p) => [p.key, p.on, p.would]), [["collect", false, 3], ["repurchase", true, null]]);
  // ONE-243: five more switches; a plan ONE cannot try beforehand has no count (null), a pass with nothing due has 0.
  const more = view([], [{ key: "sales_push", enabled: false, would_open: 0 }, { key: "restock", enabled: false, would_open: 4 },
    { key: "repair", enabled: true, would_open: null }, { key: "auto_plan", enabled: false, would_open: null },
    { key: "day_plan", enabled: false, would_open: null }, { key: "week_plan", enabled: false, would_open: 1 }]);
  assert.deepEqual(more.processes.map((p) => [p.key, p.on, p.would]),
    [["sales_push", false, 0], ["restock", false, 4], ["repair", true, null], ["auto_plan", false, null], ["day_plan", false, null]]);
  assert.ok(more.processes.every((p) => p.title && p.note));
  assert.equal(pageView({ status: 500, body: null }), null);
  assert.equal(view([]).empty, true);
});

test("NC-231-22 forms become allowed calls, anything else is refused", () => {
  const shop = { op: "shop", kind: "sapo", shop: "https://Cua-Hang.mysapo.net/", key_id: " a ", key_secret: "b" };
  assert.deepEqual(startAction(form(shop)), ["/org/start/shop", { kind: "sapo", shop: "cua-hang", secret: "a:b" }]);
  assert.deepEqual(startAction(form({ op: "process", key: "collect", to: "off" })), ["/org/start/processes", { key: "collect", enabled: false }]);
  assert.deepEqual(startAction(form({ op: "process", key: "day_plan", to: "off" })), ["/org/start/processes", { key: "day_plan", enabled: false }]);
  for (const bad of [{ ...shop, kind: "x" }, { ...shop, shop: "" }, { op: "process", key: "inquiry", to: "on" }, { op: "process", key: "collect", to: "1" }, {}])
    assert.equal(startAction(form(bad)), null);
  assert.ok(allowedPost("/org/start/shop") && allowedPost("/org/start/processes"));
  assert.ok(FILES.every((f) => allowedUpload(`/org/start/file/${f}`)) && !allowedUpload("/org/start/file/quotes"));
});

test("NC-231-23 missing columns are named from a known list, never from the API's or the address's own words", async () => {
  const to = missingParam("orders", "Missing columns: ordered_at,total,la");
  assert.equal(to, "/start?loai=orders&thieu=ordered_at,total");
  assert.deepEqual(missingView({ loai: "orders", thieu: "ordered_at,<b>" }), { file: "Đơn hàng", names: ["Ngày đặt"], sample: "orders" });
  for (const d of [undefined, "File refused: bad_csv", "Missing columns: <b>"]) assert.equal(missingParam("orders", d), null);
  for (const q of [{}, { loai: "x", thieu: "total" }, { loai: "orders", thieu: ["total"] }]) assert.equal(missingView(q), null);
  const answer = (status) => async () => new Response(JSON.stringify({ detail: "Missing columns: total" }), { status });
  const bytes = new Uint8Array([1]), token = "t".repeat(43);
  assert.equal((await apiUpload("/org/start/file/orders", token, bytes, {}, answer(422), "http://x")).body.detail, "Missing columns: total");
  assert.equal((await apiUpload("/org/start/file/orders", token, bytes, {}, answer(500), "http://x")).body, null);
});

test("NC-231-24 a sample per file; the page is in the menu of owner and admin only", () => {
  assert.deepEqual(Object.keys(TEMPLATES).sort(), [...FILES].sort());
  assert.ok(sampleFile("orders").startsWith("\ufeffMã hóa đơn;"));
  assert.equal(sampleFile("constructor"), null);
  const has = (role) => navGroups(role).some((g) => g.items.some((i) => i.href === "/start"));
  assert.deepEqual(["owner", "admin", "operator", "viewer"].map(has), [true, true, false, false]);
  assert.match(readFileSync("app/start/page.js", "utf8"), /chưa gửi gì cho khách/);
});

test("NC-245-W1 the page counts Việc nobody has, by department, and stays quiet when there is none", () => {
  const of = (unassigned) => pageView({ status: 200, body: { entities: [], processes: [], unassigned } }).unassigned;
  assert.deepEqual(of([{ department: "sales", department_name: "Bán hàng", count: 20 }, { department: "finance", department_name: "Tài chính", count: 7 }]),
    { total: 27, names: ["Bán hàng 20", "Tài chính 7"], off: [], on: [], none: ["Bán hàng", "Tài chính"] });
  for (const none of [undefined, [], [{ department_name: "Bán hàng", count: 0 }], [{ department_name: 7, count: 3 }], [{ department_name: "Bán hàng", count: -1 }], "x"]) {
    assert.deepEqual(of(none), { total: 0, names: [], off: [], on: [], none: [] });
  }
});

test("NC-247-W1 the advice is by what AI can still do in each department", () => {
  const u = pageView({ status: 200, body: { entities: [], processes: [], unassigned: [
    { department_name: "Bán hàng", count: 7, ai: "on" }, { department_name: "Tài chính", count: 4, ai: "off" },
    { department_name: "Dịch vụ kỹ thuật", count: 2, ai: "none" }, { department_name: "Kiểm soát", count: 1, ai: "maybe" }, { department_name: "Marketing", count: 0, ai: "off" }] } }).unassigned;
  assert.deepEqual([u.total, u.on, u.off, u.none], [14, ["Bán hàng"], ["Tài chính"], ["Dịch vụ kỹ thuật", "Kiểm soát"]]);
});

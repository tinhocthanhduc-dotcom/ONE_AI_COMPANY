import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { MAX_UPLOAD_BYTES, allowedDelete, allowedPost, allowedUpload, apiUpload } from "./app/lib/api.mjs";
import { SOURCE_ENTITIES, uploadSource, uploadedFile } from "./app/lib/forms.mjs";

const ID = "0f6e2c1a-1111-4222-8333-944455556666";
const form = (entries) => { const f = new FormData(); for (const [k, v] of Object.entries(entries)) f.set(k, v); return f; };

test("NC-035-10 source form maps headers, requires the required fields and refuses odd input", () => {
  const ok = uploadSource(form({ entity: "products", name: " Sản phẩm ", col_external_id: "Mã", col_name: "Tên", col_price: "Giá bán", sheet: "Hàng" }));
  assert.deepEqual(ok, { kind: "xlsx_upload", entity: "products", name: "Sản phẩm", source_ref: null, config: { sheet: "Hàng" },
    mapping: { external_id: "Mã", name: "Tên", price: "Giá bán" } });
  assert.deepEqual(uploadSource(form({ entity: "products", name: "x", col_external_id: "Mã", col_name: "Tên" })).config, {});
  for (const bad of [
    { entity: "products", name: "x", col_external_id: "Mã" },                       // required name column missing
    { entity: "employees", name: "x", col_external_id: "Mã" },                      // unknown entity
    { entity: "products", name: "x", col_external_id: "Mã", col_name: "T n" },  // control character
    { entity: "products", name: "x", col_external_id: "Mã", col_name: "Tên", sheet: "ONE_VERIFY" },
    { entity: "products", name: "x".repeat(101), col_external_id: "Mã", col_name: "Tên" },
  ]) assert.equal(uploadSource(form(bad)), null, JSON.stringify(bad));
  // Fields that do not exist (email, address) never reach the mapping. ONE-099: phone maps only to be hashed by sync.
  const customers = uploadSource(form({ entity: "customers", name: "x", col_external_id: "Mã", col_display_name: "Tên", col_phone: "SĐT", col_email: "Email", col_address: "Địa chỉ" })).mapping;
  assert.equal("email" in customers || "address" in customers, false);
  assert.equal(customers.phone, "SĐT");
  for (const def of Object.values(SOURCE_ENTITIES)) assert.ok(def.fields.some(([k, , r]) => k === "external_id" && r));
});

test("NC-035-11 only the source endpoints are added to the allowlists", () => {
  assert.equal(allowedPost("/org/data-sources"), true);
  assert.equal(allowedPost(`/org/data-sources/${ID}/sync`), true);
  assert.equal(allowedDelete(`/org/data-sources/${ID}`), true);
  assert.equal(allowedUpload(`/org/data-sources/${ID}/upload`), true);
  for (const bad of [`/org/data-sources/${ID}/secret`, `/org/data-sources/${ID}/upload`, "/org/data-sources/x/sync"]) assert.equal(allowedPost(bad), false, bad);
  for (const bad of ["/org/data-sources", `/org/agents/${ID}`, `/org/data-sources/${ID}/sync`]) assert.equal(allowedDelete(bad), false, bad);
  for (const bad of [`/org/data-sources/${ID}`, `/org/business-profile`, `/org/data-sources/${ID}/upload/x`]) assert.equal(allowedUpload(bad), false, bad);
});

test("NC-035-12 upload sends raw bytes within the limit, never a file name", async () => {
  const calls = [];
  const fetcher = async (url, init) => { calls.push([url, init]); return { ok: true, status: 201, json: async () => ({}) }; };
  const token = "t".repeat(43);
  const r = await apiUpload(`/org/data-sources/${ID}/upload`, token, new Uint8Array([80, 75, 3, 4]), {}, fetcher, "http://api");
  assert.equal(r.status, 201);
  assert.equal(calls[0][1].headers["content-type"], "application/octet-stream");
  assert.equal(calls[0][1].redirect, "error");
  assert.equal((await apiUpload(`/org/data-sources/${ID}/upload`, token, new Uint8Array(MAX_UPLOAD_BYTES + 1), {}, fetcher, "http://api")).status, 422);
  assert.equal(calls.length, 1);
  const f = new FormData();
  f.set("file", new Blob([new Uint8Array(10)]), "../../etc/passwd.xlsx");
  assert.equal((await uploadedFile(f, MAX_UPLOAD_BYTES)).length, 10);
  f.set("file", new Blob([new Uint8Array(11)]));
  assert.equal(await uploadedFile(f, 10), null);
  f.set("file", "text");
  assert.equal(await uploadedFile(f, 10), null);
});

test("NC-035-13 sources page: owner-only forms, multipart upload, typed delete confirmation, no raw HTML", () => {
  const page = readFileSync(new URL("./app/sources/page.js", import.meta.url), "utf8");
  assert.match(page, /const owner = role === "owner"/);
  assert.match(page, /owner && s\.kind === "xlsx_upload" \? \(\s*<form method="post" action="\/actions\/source-upload" encType="multipart\/form-data">/);
  assert.match(page, /owner \? \(\s*<form method="post" action="\/actions\/source-delete"/);
  assert.doesNotMatch(page, /dangerouslySetInnerHTML/);
  const del = readFileSync(new URL("./app/actions/source-delete/route.js", import.meta.url), "utf8");
  assert.match(del, /field\(form, "confirm", 10\) !== "XOA"/);
});

test("NC-035-21 Google Sheets form: link or id, required sheet and header row, never ONE_VERIFY", async () => {
  const { googleSource, spreadsheetId } = await import("./app/lib/forms.mjs");
  const id = "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-xy";
  assert.equal(spreadsheetId(`https://docs.google.com/spreadsheets/d/${id}/edit#gid=0`), id);
  assert.equal(spreadsheetId(` ${id} `), id);
  for (const bad of [`https://evil.invalid/spreadsheets/d/${id}/edit`, `http://docs.google.com/spreadsheets/d/${id}`, "short", `${id}/x`]) assert.equal(spreadsheetId(bad), null, bad);
  const base = { kind: "google_sheets", entity: "products", name: "SP", spreadsheet: id, sheet: "Hàng", header_row: "2", col_external_id: "Mã", col_name: "Tên" };
  assert.deepEqual(googleSource(form(base)), { kind: "google_sheets", entity: "products", name: "SP", source_ref: id,
    config: { sheet: "Hàng", header_row: 2 }, mapping: { external_id: "Mã", name: "Tên" } });
  for (const bad of [{ sheet: "" }, { sheet: "ONE_VERIFY" }, { header_row: "0" }, { header_row: "21" }, { header_row: "1.5" }, { spreadsheet: "x" }, { col_name: "" }])
    assert.equal(googleSource(form({ ...base, ...bad })), null, JSON.stringify(bad));
  const page = readFileSync(new URL("./app/sources/page.js", import.meta.url), "utf8");
  assert.match(page, /\{saEmail \? \(/);
  assert.match(page, /name="kind" value="google_sheets"/);
});

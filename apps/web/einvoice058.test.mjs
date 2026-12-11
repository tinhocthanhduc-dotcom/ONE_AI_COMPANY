import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { DOWNLOAD_PATH, XLSX_TYPE, allowedPost, apiDownload } from "./app/lib/api.mjs";
import { fileAction } from "./app/lib/action.mjs";
import { OPS, exportBody } from "./app/lib/einvoice.mjs";

const ID = "11111111-2222-4333-8444-555555555555";
const ID2 = "21111111-2222-4333-8444-555555555555";
const TOKEN = "t".repeat(43);

function form(values, multi = {}) {
  const data = new FormData();
  for (const [k, v] of Object.entries(values)) data.set(k, v);
  for (const [k, vs] of Object.entries(multi)) for (const v of vs) data.append(k, v);
  return data;
}

test("NC-058-W1 buyer and reference forms", () => {
  assert.deepEqual(OPS.buyer(form({ customer_id: ID, legal_name: " CTY A ", tax_code: "0312345678-001", address: "", invoice_email: "a@b.vn" })),
    [`/org/ledger/customers/${ID}/invoice-info`, { legal_name: "CTY A", tax_code: "0312345678-001", address: "", invoice_email: "a@b.vn" }, "einvoice_buyer"]);
  assert.equal(OPS.buyer(form({ customer_id: ID, tax_code: "123" })), null);
  assert.equal(OPS.buyer(form({ customer_id: ID, invoice_email: "x" })), null);
  assert.deepEqual(OPS.ref(form({ invoice_id: ID, ref: "1C26TAA-0000123", issued_on: "2026-12-09" }))[1], { ref: "1C26TAA-0000123", issued_on: "2026-12-09" });
  assert.equal(OPS.ref(form({ invoice_id: ID, ref: "=1+1", issued_on: "2026-12-09" })), null);
  for (const path of [`/org/ledger/customers/${ID}/invoice-info`, `/org/ledger/invoices/${ID}/einvoice-ref`]) assert.ok(allowedPost(path), path);
  assert.ok(!allowedPost(DOWNLOAD_PATH), "the export goes only through apiDownload");
});

test("NC-058-W2 export needs an explicit VAT rate and amount mode", () => {
  const ok = exportBody(form({ vat_rate: "8", amount_includes_vat: "no" }, { invoice_id: [ID, ID2, ID] }));
  assert.deepEqual(ok, { invoice_ids: [ID, ID2], vat_rate: "8", amount_includes_vat: false });
  assert.equal(exportBody(form({ amount_includes_vat: "yes" }, { invoice_id: [ID] })), null);
  assert.equal(exportBody(form({ vat_rate: "10" }, { invoice_id: [ID] })), null);
  assert.equal(exportBody(form({ vat_rate: "7", amount_includes_vat: "yes" }, { invoice_id: [ID] })), null);
  assert.equal(exportBody(form({ vat_rate: "10", amount_includes_vat: "yes" }, { invoice_id: ["x"] })), null);
  assert.equal(exportBody(form({ vat_rate: "10", amount_includes_vat: "yes" })), null);
  const page = readFileSync("app/einvoice/page.js", "utf8");
  assert.match(page, /<select name="vat_rate" required defaultValue="">/);
  assert.equal(/name="amount_includes_vat" value="(yes|no)" (required )?(defaultChecked|checked)/.test(page), false);
});

test("NC-058-W3 apiDownload: fixed path, only an xlsx within bounds", async () => {
  await assert.rejects(apiDownload("/org/ledger/plans", TOKEN, {}), /not allowed/);
  const reply = (type, bytes, status = 200) => async () => new Response(bytes, { status, headers: { "content-type": type } });
  assert.equal((await apiDownload(DOWNLOAD_PATH, TOKEN, {}, reply(XLSX_TYPE, new Uint8Array([80, 75])))).status, 200);
  assert.equal((await apiDownload(DOWNLOAD_PATH, TOKEN, {}, reply("text/html", "<script>"))).status, 502);
  assert.equal((await apiDownload(DOWNLOAD_PATH, TOKEN, {}, reply(XLSX_TYPE, new Uint8Array(5_000_001)))).status, 502);
  assert.equal((await apiDownload(DOWNLOAD_PATH, TOKEN, {}, reply(XLSX_TYPE, null, 409))).status, 409);
  assert.equal((await apiDownload(DOWNLOAD_PATH, "bad", {})).status, 401);
});

test("NC-058-W4 download route: fileAction (Origin + session), the only download route", async () => {
  assert.deepEqual(readdirSync("app/downloads").sort(), ["app-key", "einvoice"]); // ONE-114: a new app key, shown once
  const source = readFileSync("app/downloads/einvoice/route.js", "utf8");
  assert.match(source, /export const POST = fileAction\(/);
  assert.equal(/export (async )?function (GET|PUT|PATCH|DELETE)|request\.url|NextResponse\.redirect|fetch\(/.test(source), false);
  let called = 0;
  const POST = fileAction(async () => { called += 1; return { back: "/einvoice", error: "conflict" }; });
  const req = (headers, cookie) => ({ headers: new Headers(headers), cookies: { get: () => (cookie ? { value: cookie } : undefined) }, formData: async () => new FormData() });
  assert.equal((await POST(req({ origin: "https://evil.invalid", host: "localhost:3000" }, TOKEN))).status, 403);
  assert.equal((await POST(req({ origin: "http://localhost:3000", host: "localhost:3000" }))).headers.get("location"), "/login");
  assert.equal(called, 0);
  const done = await POST(req({ origin: "http://localhost:3000", host: "localhost:3000" }, TOKEN));
  assert.equal(done.status, 303);
  assert.equal(done.headers.get("location"), "/einvoice?error=conflict");
});

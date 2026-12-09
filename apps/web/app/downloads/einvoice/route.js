import { NextResponse } from "next/server.js";
import { DOWNLOAD_PATH, XLSX_TYPE, apiDownload } from "../../lib/api.mjs";
import { errorCode, fileAction } from "../../lib/action.mjs";
import { exportBody } from "../../lib/einvoice.mjs";

// ONE-058: the e-invoice draft workbook (owner). A file for the owner to import into the e-invoice
// software; nothing is issued or sent from ONE.
export const POST = fileAction(async ({ form, token }) => {
  const back = "/einvoice";
  const body = exportBody(form);
  if (!body) return { back, error: "input" };
  const r = await apiDownload(DOWNLOAD_PATH, token, body);
  if (r.status !== 200) return { back, status: r.status, error: errorCode(r.status) };
  return new NextResponse(r.bytes, { status: 200, headers: {
    "content-type": XLSX_TYPE, "content-disposition": 'attachment; filename="one-hoa-don-nhap.xlsx"',
    "cache-control": "no-store", "x-content-type-options": "nosniff" } });
});

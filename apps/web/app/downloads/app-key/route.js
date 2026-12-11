import { NextResponse } from "next/server.js";
import { apiPost } from "../../lib/api.mjs";
import { errorCode, fileAction } from "../../lib/action.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { appAction, keyText } from "../../lib/apps.mjs";

// ONE-114: the owner connects a department app. Its new key is answered once as plain text that is never cached;
// it is never put in a URL or a cookie, and ONE keeps only its hash.
export const POST = fileAction(async ({ form, token, headers }) => {
  const back = "/apps";
  const request = form.get("op") === "create" ? appAction(form) : null;
  if (!request) return { back, error: "input" };
  const [path, body] = request;
  const r = await apiPost(path, token, body, { headers: forwardIpHeader(headers) });
  if (r.status !== 201) return { back, status: r.status, error: errorCode(r.status) };
  const key = typeof r.body?.key === "string" && /^one_app_[A-Za-z0-9_-]{43}$/.test(r.body.key) ? r.body.key : null;
  if (!key) return { back, error: "api" };
  return new NextResponse(keyText(body.name, key), { status: 200, headers: {
    "content-type": "text/plain; charset=utf-8", "cache-control": "no-store", "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer" } });
});

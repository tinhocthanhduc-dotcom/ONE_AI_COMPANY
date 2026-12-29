// Server-side calls to the ONE API. The session token never reaches client JavaScript.
export const SESSION_COOKIE = "one_session";
const PATH = /^\/(me|org\/[a-z0-9\-/?=&_]*)$/;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

export function apiUrl() {
  return process.env.API_URL || "http://localhost:8000";
}

export function isUuid(value) {
  return typeof value === "string" && UUID.test(value);
}

// Token shape the API issues (token_urlsafe(32)); anything else is not sent upstream.
export function validToken(token) {
  return typeof token === "string" && /^[A-Za-z0-9_-]{20,256}$/.test(token);
}

export async function apiGet(path, token, fetcher = fetch, base = apiUrl()) {
  if (!PATH.test(path)) throw new Error("path not allowed");
  if (!validToken(token)) return { status: 401, body: null };
  try {
    const response = await fetcher(`${base}${path}`, {
      headers: { authorization: `Bearer ${token}`, accept: "application/json" },
      cache: "no-store",
      redirect: "error",
      signal: AbortSignal.timeout(5000),
    });
    const body = response.ok ? await response.json() : null;
    return { status: response.status, body };
  } catch {
    return { status: 502, body: null };
  }
}

// POST targets the web may call; anything else is refused before a request is made.
const ID = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}";
// ONE-038: ONE's own ledger (owner; the API answers only in the ONE organization). ONE-051: manual
// assign/ignore of bank transfers the code did not match.
const LEDGER_POST = `ledger/(plans|customers|subscriptions|invoices|invoices/from-subscriptions|payments|expenses|expenses/import-ai|capital|subscriptions/${ID}/end|invoices/${ID}/(issue|void|einvoice-ref)|customers/${ID}/invoice-info|(payments|expenses|capital)/${ID}/void|bank-transactions/${ID}/(assign|ignore))`;
const POST_PATH = new RegExp(`^/org/(ask|agents|agents/${ID}/status|agents/${ID}/model|tasks|tasks/${ID}/transition|approvals/${ID}/decide|budgets|policy-versions|business-profile|data-sources|data-sources/app-key|data-sources/${ID}/sync|schedules|schedules/${ID}/status|outbound/prepare|outbound/${ID}/reconcile|outbound/wordpress/prepare|outbound/facebook/prepare|outbound/messenger/prepare|outbound/email-bulk/prepare|outbound/${ID}/withdraw|channels/wordpress|channels/facebook|channels/brevo|channels/web-form|content-plan|content-plan/pace|content-plan/videos/refresh|content-plan/items/${ID}|consents|consents/import|consents/${ID}/(withdraw|erase)|support/tickets|support/tickets/${ID}/(answer|close)|support/templates|support/templates/${ID}/retire|support/reviews/${ID}/reply|support/reviews/${ID}/reply/cancel|one-leads|one-leads/${ID}/(stage|follow-up|consent|erase|reply/prepare)|cases|cases/${ID}/(advance|note|assign|cancel|promise|quote|to-quote|app-decision|restock)|requests|requests/${ID}/(plan|items|decide)|goals/\\d{4}-(0[1-9]|1[0-2])/(goal|target|split)|inquiries|inquiries/${ID}/(stage|contact)|prospects/import|prospects/${ID}/result|review-asks/settings|effect/settings|send-switches|agent-staff/departments|agent-staff/drafts/decide|agent-staff/drafts/zalo|agent-staff/drafts/${ID}/(edit|redraft|zalo|zalo-cancel)|agent-staff/wordings|agent-staff/wordings/${ID}|autonomy/rules|autonomy/rules/${ID}/pause|autonomy/stop-all|morning/approve|action-plans/${ID}/decide|review-asks/${ID}/result|ad-plans|ad-plans/${ID}/(decide|status|spend)|new-customer-reviews|my/cases|my/cases/${ID}/(accept|start|done|decline|promise|quote|to-quote)|staff/${ID}|staff/accounts|staff/assign-open|staff/${ID}/(status|password)|staff/targets/\\d{4}-(0[1-9]|1[0-2])|apps|apps/${ID}/(revoke|scopes|customer-source)|app-briefs|app-briefs/${ID}/(send|cancel)|contracts|contracts/${ID}|stock/moves|stock/items|start/shop|start/processes|contracts/${ID}/items/${ID}/done|${LEDGER_POST})$`);

// ONE-175: the one POST outside /org: the signed-in person changes their own password.
export const PASSWORD_PATH = "/auth/password";

export function allowedPost(path) {
  return typeof path === "string" && (path === PASSWORD_PATH || POST_PATH.test(path));
}

// PATCH targets: only a budget's limit (owner, enforced by the API).
const PATCH_PATH = new RegExp(`^/org/budgets/${ID}$`);

export function allowedPatch(path) {
  return typeof path === "string" && PATCH_PATH.test(path);
}

// ONE-035: DELETE only a data source, and raw file upload only to a source's upload endpoint.
// ONE-046: and the WordPress channel connection (owner).
const DELETE_PATH = new RegExp(`^/org/(data-sources/${ID}|orders/${ID}/recipient|channels/wordpress|channels/facebook|channels/brevo|channels/web-form)$`);
const UPLOAD_PATH = new RegExp(`^/org/(data-sources/${ID}/upload|start/file/(products|customers|orders|inventory|receivables))$`);
export const MAX_UPLOAD_BYTES = 5_000_000; // must match file_reader.MAX_FILE_BYTES in the API

export function allowedDelete(path) {
  return typeof path === "string" && DELETE_PATH.test(path);
}

export function allowedUpload(path) {
  return typeof path === "string" && UPLOAD_PATH.test(path);
}

async function send(method, path, token, body, { idempotencyKey, headers = {} }, fetcher, base) {
  if (!validToken(token)) return { status: 401, body: null };
  try {
    const response = await fetcher(`${base}${path}`, {
      method,
      headers: {
        ...headers,
        authorization: `Bearer ${token}`,
        accept: "application/json",
        "content-type": "application/json",
        ...(idempotencyKey ? { "idempotency-key": idempotencyKey } : {}),
      },
      body: JSON.stringify(body),
      cache: "no-store",
      redirect: "error",
      signal: AbortSignal.timeout(5000),
    });
    const parsed = response.ok ? await response.json() : null;
    return { status: response.status, body: parsed };
  } catch {
    return { status: 502, body: null };
  }
}

export async function apiDelete(path, token, { headers = {} } = {}, fetcher = fetch, base = apiUrl()) {
  if (!allowedDelete(path)) throw new Error("path not allowed");
  if (!validToken(token)) return { status: 401, body: null };
  try {
    const response = await fetcher(`${base}${path}`, {
      method: "DELETE",
      headers: { ...headers, authorization: `Bearer ${token}`, accept: "application/json" },
      cache: "no-store", redirect: "error", signal: AbortSignal.timeout(5000),
    });
    return { status: response.status, body: response.ok ? await response.json() : null };
  } catch {
    return { status: 502, body: null };
  }
}

// The file bytes go as the request body; the API decides the format from the bytes themselves.
export async function apiUpload(path, token, bytes, { headers = {} } = {}, fetcher = fetch, base = apiUrl()) {
  if (!allowedUpload(path)) throw new Error("path not allowed");
  if (!(bytes instanceof Uint8Array) || bytes.length < 1 || bytes.length > MAX_UPLOAD_BYTES) return { status: 422, body: null };
  if (!validToken(token)) return { status: 401, body: null };
  try {
    const response = await fetcher(`${base}${path}`, {
      method: "POST",
      headers: { ...headers, authorization: `Bearer ${token}`, accept: "application/json", "content-type": "application/octet-stream" },
      body: bytes,
      cache: "no-store", redirect: "error", signal: AbortSignal.timeout(30000),
    });
    // ONE-231: a refused file (422) also says why, for start.mjs to read the names of missing columns from.
    return { status: response.status, body: response.ok || response.status === 422 ? await response.json() : null };
  } catch {
    return { status: 502, body: null };
  }
}

export async function apiPost(path, token, body, options = {}, fetcher = fetch, base = apiUrl()) {
  if (!allowedPost(path)) throw new Error("path not allowed");
  return send("POST", path, token, body, options, fetcher, base);
}

export async function apiPatch(path, token, body, options = {}, fetcher = fetch, base = apiUrl()) {
  if (!allowedPatch(path)) throw new Error("path not allowed");
  return send("PATCH", path, token, body, options, fetcher, base);
}

// ONE-058: the only file the web downloads from the API: the e-invoice draft workbook (owner, ONE organization).
export const DOWNLOAD_PATH = "/org/ledger/einvoice/export";
export const XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
export const MAX_DOWNLOAD_BYTES = 5_000_000;

export async function apiDownload(path, token, body, fetcher = fetch, base = apiUrl()) {
  if (path !== DOWNLOAD_PATH) throw new Error("path not allowed");
  if (!validToken(token)) return { status: 401, bytes: null };
  try {
    const response = await fetcher(`${base}${path}`, {
      method: "POST",
      headers: { authorization: `Bearer ${token}`, accept: XLSX_TYPE, "content-type": "application/json" },
      body: JSON.stringify(body),
      cache: "no-store", redirect: "error", signal: AbortSignal.timeout(15000),
    });
    if (!response.ok) return { status: response.status, bytes: null };
    // Only the expected file type, within a size bound; anything else is treated as an API error.
    if (response.headers.get("content-type") !== XLSX_TYPE) return { status: 502, bytes: null };
    const bytes = new Uint8Array(await response.arrayBuffer());
    if (bytes.length < 1 || bytes.length > MAX_DOWNLOAD_BYTES) return { status: 502, bytes: null };
    return { status: 200, bytes };
  } catch {
    return { status: 502, bytes: null };
  }
}

// Pull the session token out of the API's Set-Cookie headers.
export function sessionFromSetCookie(headers) {
  for (const header of headers) {
    const [pair] = header.split(";");
    const index = pair.indexOf("=");
    if (index > 0 && pair.slice(0, index).trim() === SESSION_COOKIE) {
      const token = pair.slice(index + 1).trim();
      if (validToken(token)) return token;
    }
  }
  return null;
}

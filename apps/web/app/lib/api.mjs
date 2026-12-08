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
const POST_PATH = new RegExp(`^/org/(agents|agents/${ID}/status|agents/${ID}/model|tasks|tasks/${ID}/transition|approvals/${ID}/decide|budgets|policy-versions|business-profile)$`);

export function allowedPost(path) {
  return typeof path === "string" && POST_PATH.test(path);
}

// PATCH targets: only a budget's limit (owner, enforced by the API).
const PATCH_PATH = new RegExp(`^/org/budgets/${ID}$`);

export function allowedPatch(path) {
  return typeof path === "string" && PATCH_PATH.test(path);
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

export async function apiPost(path, token, body, options = {}, fetcher = fetch, base = apiUrl()) {
  if (!allowedPost(path)) throw new Error("path not allowed");
  return send("POST", path, token, body, options, fetcher, base);
}

export async function apiPatch(path, token, body, options = {}, fetcher = fetch, base = apiUrl()) {
  if (!allowedPatch(path)) throw new Error("path not allowed");
  return send("PATCH", path, token, body, options, fetcher, base);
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

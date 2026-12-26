// Shared shape of every form POST: same-origin check, session cookie, form parse,
// one or more API calls, then a 303 to a relative location with ?ok= or ?error=.
import { NextResponse } from "next/server.js";
import { SESSION_COOKIE, validToken } from "./api.mjs";
import { sameOrigin } from "./origin.mjs";

export function seeOther(location) {
  return new NextResponse(null, { status: 303, headers: { location } });
}

export function withParam(path, key, value) {
  return `${path}${path.includes("?") ? "&" : "?"}${key}=${encodeURIComponent(value)}`;
}

// API status → short code shown on the page (never the API's own text).
export function errorCode(status) {
  if (status === 401) return "session";
  if (status === 402) return "plan"; // ONE-232: the plan has no room
  if (status === 403) return "forbidden";
  if (status === 404) return "notfound";
  if (status === 409) return "conflict";
  if (status === 422) return "input";
  return "api";
}

export function formAction(handler) {
  return async function POST(request) {
    if (!sameOrigin(request)) return new NextResponse("Forbidden", { status: 403 });
    const token = request.cookies.get(SESSION_COOKIE)?.value;
    if (!validToken(token)) return seeOther("/login");
    let form;
    try {
      form = await request.formData();
    } catch {
      return new NextResponse("Bad request", { status: 400 });
    }
    const result = await handler({ form, token, headers: request.headers });
    if (result.status === 401) return seeOther("/login");
    const done = seeOther(result.error ? withParam(result.back, "error", result.error) : withParam(result.back, "ok", result.ok || "1"));
    if (result.cookie) done.cookies.set(result.cookie.name, result.cookie.value, { httpOnly: true, secure: true, sameSite: "lax", path: "/", maxAge: 365 * 86400 });
    return done;
  };
}

// ONE-058: same checks as formAction, but the handler returns its own Response (a file download), or
// { back, error } for a relative 303 back to the page.
export function fileAction(handler) {
  return async function POST(request) {
    if (!sameOrigin(request)) return new NextResponse("Forbidden", { status: 403 });
    const token = request.cookies.get(SESSION_COOKIE)?.value;
    if (!validToken(token)) return seeOther("/login");
    let form;
    try {
      form = await request.formData();
    } catch {
      return new NextResponse("Bad request", { status: 400 });
    }
    const result = await handler({ form, token, headers: request.headers });
    if (result instanceof NextResponse) return result;
    if (result.status === 401) return seeOther("/login");
    return seeOther(withParam(result.back, "error", result.error || "api"));
  };
}

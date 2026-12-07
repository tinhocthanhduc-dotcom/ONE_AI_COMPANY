import { NextResponse } from "next/server";
import { apiUrl, SESSION_COOKIE, sessionFromSetCookie } from "../../lib/api.mjs";
import { forwardIpHeader } from "../../lib/clientip.mjs";
import { sameOrigin } from "../../lib/origin.mjs";

const COOKIE = { httpOnly: true, secure: true, sameSite: "lax", path: "/" };

// Relative Location: correct behind any host or reverse proxy.
function seeOther(location) {
  return new NextResponse(null, { status: 303, headers: { location } });
}

export async function POST(request) {
  if (!sameOrigin(request)) return new NextResponse("Forbidden", { status: 403 });
  const form = await request.formData();
  const email = form.get("email");
  const password = form.get("password");
  const back = "/login?error=1";
  if (typeof email !== "string" || typeof password !== "string" || !email || !password || email.length > 320 || password.length > 1024) {
    return seeOther(back);
  }
  let token = null;
  try {
    const response = await fetch(`${apiUrl()}/auth/login`, {
      method: "POST",
      // Set by server.mjs from the socket; the API trusts it only from ONE_TRUSTED_PROXIES.
      headers: { "content-type": "application/json", ...forwardIpHeader(request.headers) },
      body: JSON.stringify({ email, password }),
      cache: "no-store",
      redirect: "error",
      signal: AbortSignal.timeout(5000),
    });
    if (response.ok) token = sessionFromSetCookie(response.headers.getSetCookie());
  } catch {
    token = null;
  }
  if (!token) return seeOther(back);
  const result = seeOther("/tasks");
  result.cookies.set(SESSION_COOKIE, token, { ...COOKIE, maxAge: 12 * 3600 });
  return result;
}

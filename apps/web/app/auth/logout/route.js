import { NextResponse } from "next/server";
import { apiUrl, SESSION_COOKIE, validToken } from "../../lib/api.mjs";
import { sameOrigin } from "../../lib/origin.mjs";

export async function POST(request) {
  if (!sameOrigin(request)) return new NextResponse("Forbidden", { status: 403 });
  const token = request.cookies.get(SESSION_COOKIE)?.value;
  if (validToken(token)) {
    try {
      await fetch(`${apiUrl()}/auth/logout`, {
        method: "POST",
        headers: { authorization: `Bearer ${token}` },
        cache: "no-store",
        redirect: "error",
        signal: AbortSignal.timeout(5000),
      });
    } catch {
      // The cookie is removed below either way; the API session expires on its own.
    }
  }
  const result = NextResponse.redirect(new URL("/login", request.url), 303);
  result.cookies.set(SESSION_COOKIE, "", { httpOnly: true, secure: true, sameSite: "lax", path: "/", maxAge: 0 });
  return result;
}

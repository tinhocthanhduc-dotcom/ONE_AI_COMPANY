import { NextResponse } from "next/server";
import { apiUrl, SESSION_COOKIE, sessionFromSetCookie } from "../../lib/api.mjs";
import { sameOrigin } from "../../lib/origin.mjs";

const COOKIE = { httpOnly: true, secure: true, sameSite: "lax", path: "/" };

export async function POST(request) {
  if (!sameOrigin(request)) return new NextResponse("Forbidden", { status: 403 });
  const form = await request.formData();
  const email = form.get("email");
  const password = form.get("password");
  const back = new URL("/login?error=1", request.url);
  if (typeof email !== "string" || typeof password !== "string" || !email || !password || email.length > 320 || password.length > 1024) {
    return NextResponse.redirect(back, 303);
  }
  let token = null;
  try {
    const response = await fetch(`${apiUrl()}/auth/login`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ email, password }),
      cache: "no-store",
      redirect: "error",
      signal: AbortSignal.timeout(5000),
    });
    if (response.ok) token = sessionFromSetCookie(response.headers.getSetCookie());
  } catch {
    token = null;
  }
  if (!token) return NextResponse.redirect(back, 303);
  const result = NextResponse.redirect(new URL("/tasks", request.url), 303);
  result.cookies.set(SESSION_COOKIE, token, { ...COOKIE, maxAge: 12 * 3600 });
  return result;
}

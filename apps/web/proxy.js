import { NextResponse } from "next/server";
import { cspFor, newNonce } from "./app/lib/csp.mjs";

export function proxy(request) {
  const csp = cspFor(newNonce(), process.env.NODE_ENV === "development");
  const headers = new Headers(request.headers);
  headers.set("content-security-policy", csp);
  const response = NextResponse.next({ request: { headers } });
  response.headers.set("Content-Security-Policy", csp);
  return response;
}

// Every path except build assets (which carry no inline script).
export const config = { matcher: ["/((?!_next/static|_next/image|favicon.ico).*)"] };

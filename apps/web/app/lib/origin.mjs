// CSRF guard for state-changing route handlers: the browser must send an Origin that
// matches the host serving this app. A missing Origin is refused.
export function sameOrigin(request) {
  const origin = request.headers.get("origin");
  const host = request.headers.get("host");
  if (!origin || !host) return false;
  try {
    return new URL(origin).host === host;
  } catch {
    return false;
  }
}

// Per-request Content-Security-Policy. Scripts run only with this request's nonce (Next.js adds
// it to its own scripts when it sees the nonce in the request CSP header); no 'unsafe-inline'.
// style-src keeps 'unsafe-inline' (style attributes cannot carry a nonce; lower risk than scripts).
export function newNonce() {
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  return btoa(String.fromCharCode(...bytes));
}

export function cspFor(nonce, dev = false) {
  return [
    "default-src 'self'",
    `script-src 'self' 'nonce-${nonce}' 'strict-dynamic'${dev ? " 'unsafe-eval'" : ""}`,
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self'",
    "font-src 'self'",
    "connect-src 'self'",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
  ].join("; ");
}

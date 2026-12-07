// Security headers for every response. The Content-Security-Policy (with a per-request
// script nonce) is set in proxy.js; React escapes all report text, these are defense in depth.
export const securityHeaders = [
  { key: "X-Frame-Options", value: "DENY" },
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "Referrer-Policy", value: "same-origin" }, // "no-referrer" makes Chrome send Origin: null on form posts
  { key: "Cache-Control", value: "no-store" },
];

const config = {
  poweredByHeader: false,
  async headers() {
    return [{ source: "/:path*", headers: securityHeaders }];
  },
};

export default config;

// The browser's address, decided from the TCP socket (server.mjs), never from client headers.
// Only when the direct peer is a reverse proxy listed in WEB_TRUSTED_PROXIES is the last
// X-Forwarded-For entry (the one that proxy appended) used instead.
import { isIP } from "node:net";

export const CLIENT_IP_HEADER = "x-one-client-ip";

export function normalizeIp(value) {
  if (typeof value !== "string") return null;
  const ip = value.trim().replace(/^::ffff:(?=\d+\.\d+\.\d+\.\d+$)/, "");
  return isIP(ip) ? ip : null;
}

export function clientIp(peer, forwardedFor, trusted = "") {
  const direct = normalizeIp(peer);
  const proxies = new Set(String(trusted).split(",").map((s) => normalizeIp(s)).filter(Boolean));
  if (direct && proxies.has(direct) && typeof forwardedFor === "string") {
    const last = normalizeIp(forwardedFor.split(",").at(-1));
    if (last) return last;
  }
  return direct;
}

// Header to send to the API: only a well-formed address set by server.mjs.
export function forwardIpHeader(headers) {
  const ip = normalizeIp(headers.get(CLIENT_IP_HEADER));
  return ip ? { [CLIENT_IP_HEADER]: ip } : {};
}

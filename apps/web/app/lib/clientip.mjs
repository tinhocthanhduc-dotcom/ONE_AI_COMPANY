// The browser's address, decided from the TCP socket (server.mjs), never from client headers.
// Only when the direct peer is a reverse proxy listed in WEB_TRUSTED_PROXIES (IPs or CIDRs) is
// the last X-Forwarded-For entry (the one that proxy appended) used instead.
import { BlockList, isIP } from "node:net";
import { timingSafeEqual } from "node:crypto";

export const CLIENT_IP_HEADER = "x-one-client-ip";
// Proves the address header was set by server.mjs in this process. Under `next start` or
// `next dev` no token exists, so a client-sent address is never forwarded to the API.
export const CLIENT_IP_TOKEN_HEADER = "x-one-client-ip-token";
export const CLIENT_IP_TOKEN_ENV = "ONE_WEB_CLIENT_IP_TOKEN";

export function normalizeIp(value) {
  if (typeof value !== "string") return null;
  const ip = value.trim().replace(/^::ffff:(?=\d+\.\d+\.\d+\.\d+$)/i, "");
  return isIP(ip) ? ip : null;
}

const listCache = new Map();
export function trustedList(trusted = "") {
  const key = String(trusted);
  if (listCache.has(key)) return listCache.get(key);
  const list = new BlockList();
  for (const raw of key.split(",")) {
    const entry = raw.trim();
    if (!entry) continue;
    const [addr, bits, extra] = entry.split("/");
    const ip = normalizeIp(addr);
    if (!ip || extra !== undefined) continue;
    const type = isIP(ip) === 6 ? "ipv6" : "ipv4";
    if (bits === undefined) { list.addAddress(ip, type); continue; }
    const prefix = Number(bits);
    if (!/^\d{1,3}$/.test(bits) || prefix > (type === "ipv6" ? 128 : 32)) continue;
    list.addSubnet(ip, prefix, type);
  }
  listCache.set(key, list);
  return list;
}

function isTrusted(ip, trusted) {
  return trustedList(trusted).check(ip, isIP(ip) === 6 ? "ipv6" : "ipv4");
}

export function clientIp(peer, forwardedFor, trusted = "") {
  const direct = normalizeIp(peer);
  if (direct && isTrusted(direct, trusted) && typeof forwardedFor === "string") {
    const last = normalizeIp(forwardedFor.split(",").at(-1));
    if (last) return last;
  }
  return direct;
}

function tokenMatches(sent, expected) {
  if (typeof sent !== "string" || typeof expected !== "string" || expected.length < 32) return false;
  const a = Buffer.from(sent);
  const b = Buffer.from(expected);
  return a.length === b.length && timingSafeEqual(a, b);
}

// Header to send to the API: only a well-formed address set by server.mjs in this process.
export function forwardIpHeader(headers, expected = process.env[CLIENT_IP_TOKEN_ENV]) {
  if (!tokenMatches(headers.get(CLIENT_IP_TOKEN_HEADER), expected)) return {};
  const ip = normalizeIp(headers.get(CLIENT_IP_HEADER));
  return ip ? { [CLIENT_IP_HEADER]: ip } : {};
}

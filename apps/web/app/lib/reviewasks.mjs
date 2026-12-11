// ONE-101: ask customers for a review and a referral after an order. Checked before anything reaches the API (the
// API is the authority: the list is admin+, staff record results only on their own cases). Nothing is sent by ONE.
import { field, oneOf, uuid } from "./forms.mjs";

export const RESULTS = { pending: "Chờ hỏi", asked: "Đã hỏi", declined: "Khách không muốn", unreachable: "Không liên lạc được", not_needed: "Không cần" };
export const STAFF_RESULTS = ["asked", "declined", "unreachable"];
const REVIEW_HOSTS = ["g.page", "maps.app.goo.gl", "search.google.com", "www.google.com", "google.com", "g.co"];

function optional(f, name, max) {
  const raw = f.get(name);
  if (raw === null || raw === "") return "";
  return field(f, name, max);
}

// "" or an https Google Maps/Business link (same rule as the API); null when not allowed.
export function reviewUrl(raw) {
  if (raw === null || raw === "") return "";
  if (typeof raw !== "string" || raw.length > 300 || /\s/.test(raw.trim())) return null;
  const value = raw.trim();
  let u;
  try { u = new URL(value); } catch { return null; }
  if (u.protocol !== "https:" || u.username || u.password || u.port || u.hash || !REVIEW_HOSTS.includes(u.hostname)) return null;
  if ((u.hostname === "www.google.com" || u.hostname === "google.com") && !u.pathname.startsWith("/maps")) return null;
  const lower = value.toLowerCase();
  if (value.includes("..") || lower.includes("%2e") || lower.includes("%2f") || value.includes("\\")) return null;
  if (u.hostname === "search.google.com" && !u.pathname.startsWith("/local/writereview")) return null;
  return value;
}

export const OPS = {
  settings: (f) => {
    const url = reviewUrl(f.get("review_url"));
    return url === null ? null : ["/org/review-asks/settings", { review_url: url }, "review_settings"];
  },
  result: (f) => {
    const id = uuid(f, "ask_id");
    const result = oneOf(f, "result", STAFF_RESULTS);
    const note = optional(f, "note", 300);
    if (!id || !result || note === null) return null;
    if (result !== "asked") {
      if (!note) return null;
      return [`/org/review-asks/${id}/result`, { result, note }, "review_result"];
    }
    const body = { result, reviewed: f.get("reviewed") === "1", note };
    const name = optional(f, "ref_name", 200);
    const phone = optional(f, "ref_phone", 20);
    const tax = optional(f, "ref_tax_code", 20);
    const need = optional(f, "ref_need", 1000);
    if ([name, phone, tax, need].includes(null)) return null;
    if (name || phone || tax) {
      if (!name || (!phone && !tax)) return null;
      body.referral = { name, ...(phone ? { phone } : {}), ...(tax ? { tax_code: tax } : {}), need };
    }
    return [`/org/review-asks/${id}/result`, body, "review_result"];
  },
};

export function backTo(raw) {
  return raw === "/my" ? "/my" : "/reviews";
}

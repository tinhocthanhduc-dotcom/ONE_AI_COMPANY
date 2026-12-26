// ONE-227: repair follow-up. Reads GET /org/repairs (synced open service tickets); nothing is changed from this page.
import { isUuid } from "./api.mjs";
import { text } from "./report.mjs";
import { maybeVnd } from "./revenue.mjs";

const list = (v) => (Array.isArray(v) ? v : []);
const count = (v) => (Number.isSafeInteger(v) && v >= 0 ? v : 0);

function job(j, details) {
  const parts = [`${count(j?.days)} ngày`, ...details(j ?? {})].filter(Boolean);
  return { title: [text(j?.number), text(j?.customer) || "Khách chưa khớp"].filter(Boolean).join(" · "), meta: parts.join(" · "),
    href: isUuid(j?.case_id) ? `/cases/${j.case_id}` : null };
}

export function pageView(res) {
  const b = res?.status === 200 && res.body && typeof res.body === "object" ? res.body : null;
  if (!b) return null;
  return {
    known: b.known === true, fresh: b.fresh === true,
    counts: { open: count(b.stages?.open), waiting: count(b.stages?.waiting_customer), ready: count(b.stages?.ready) },
    quotes: list(b.quotes).map((j) => job(j, (x) => [Number.isSafeInteger(x.amount_minor) && maybeVnd(x.amount_minor),
      x.opened === true ? "khách đã xem" : x.opened === false && "khách chưa xem"])),
    ready: list(b.ready).map((j) => job(j, (x) => [x.repaired === false ? "khách không sửa" : "đã sửa xong"])),
    late: list(b.late).map((j) => job(j, () => [])),
    warranties: list(b.warranties).map((w) => ({ title: text(w?.customer) || "Khách chưa khớp", until: text(w?.until),
      meta: [`${count(w?.machines)} máy`, list(w?.models).map(text).filter(Boolean).join(", ")].filter(Boolean).join(" · "),
      href: isUuid(w?.case_id) ? `/cases/${w.case_id}` : null })),
  };
}

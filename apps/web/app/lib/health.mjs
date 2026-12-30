// ONE-217: is ONE itself working. Plain view data from GET /org/health and from the "health" part of the command
// center and the morning brief. React renders the strings as text.
import { vnDateTime } from "./datetime.mjs";
import { text } from "./report.mjs";

const list = (v) => (Array.isArray(v) ? v.filter((x) => x && typeof x === "object") : []);
const int = (v) => (Number.isInteger(v) && v >= 0 ? v : 0);

// { total, lines } for the alert on "Hôm nay" and the brief; null when nothing is broken or the API sent none.
export function healthAlert(health) {
  const lines = Array.isArray(health?.lines) ? health.lines.filter((l) => typeof l === "string" && l.trim()).slice(0, 3) : [];
  if (!lines.length) return null;
  return { lines, more: Math.max(int(health.total) - lines.length, 0) };
}

// ONE-244: the kind of error and the place in ONE's code, for whoever repairs it. Anything else is not shown.
const cause = (v) => (typeof v === "string" && /^[A-Za-z0-9_.:<>? -]{1,120}$/.test(v) ? v : "");

export const SOURCE_STATES = { key_rejected: "Bị từ chối khóa", failed: "Đang lỗi", late: "Chậm đồng bộ" };

export function healthView(res) {
  const b = res?.status === 200 && res.body && typeof res.body === "object" ? res.body : null;
  if (!b) return null;
  return {
    ok: b.ok === true,
    checkedAt: vnDateTime(b.checked_at),
    problems: list(b.problems).map((p) => text(p.text)).filter(Boolean),
    workerAlive: b.worker?.alive === true,
    lastBeat: vnDateTime(b.worker?.last_beat_at),
    steps: list(b.steps).map((s) => ({ step: text(s.title) || text(s.step), at: vnDateTime(s.last_failed_at), failures: int(s.failures), cause: cause(s.cause) })),
    sources: list(b.sources).filter((s) => Object.hasOwn(SOURCE_STATES, s.state))
      .map((s) => ({ name: text(s.name), state: SOURCE_STATES[s.state], synced: vnDateTime(s.last_synced_at) || "chưa lần nào" })),
    apps: list(b.apps).map((a) => ({ name: text(a.name), silent: a.silent === true, used: vnDateTime(a.last_used_at) || "chưa lần nào" })),
  };
}

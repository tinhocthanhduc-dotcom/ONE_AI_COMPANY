// ONE-232: what the plan includes and how much of it is used, from GET /org/plan.
import { text } from "./report.mjs";

const NAMES = { runs: "Lượt agent chạy tháng này", agents: "Agent đang bật", sources: "Nguồn dữ liệu", users: "Người dùng" };
const count = (v) => (Number.isSafeInteger(v) && v >= 0 ? v : 0);

export function planView(res) {
  const p = res?.status === 200 ? res.body?.plan : null;
  if (!p || typeof p !== "object") return null; // no plan: nothing is limited, nothing to show
  const by = new Map((Array.isArray(p.limits) ? p.limits : []).map((l) => [l?.what, l]));
  return { name: text(p.name), rows: Object.keys(NAMES).filter((k) => by.has(k)).map((k) => {
    const used = count(by.get(k).used), limit = by.get(k).limit === null ? null : count(by.get(k).limit);
    return { name: NAMES[k], line: limit === null ? `${used}, không giới hạn` : `${used} / ${limit}`, full: limit !== null && used >= limit };
  }) };
}

// ONE-212: the AI team page. Turns GET /org/team into plain strings and links; the API counts everything.
import { isUuid } from "./api.mjs";
import { ROLE_LABELS } from "./forms.mjs";

export const STATES = {
  running: ["Đang làm", "state-busy"], queued: ["Chờ chạy", "state-busy"], no_budget: ["Hết ngân sách", "state-warn"],
  idle: ["Rảnh", ""], paused: ["Tạm dừng", ""],
};
// What waits for the owner: sentence and page.
const DECIDE = {
  drafts: ["tin AI soạn chờ anh/chị gửi", "/ai-staff"],
  approvals: ["mục chờ duyệt", "/approvals"],
  requests: ["yêu cầu đã làm xong, chờ nghiệm thu", "/requests"],
  exceptions: ["Việc nhắc 3 lần chưa xong", "/cases?view=exceptions"],
};
const own = (table, key) => (typeof key === "string" && Object.hasOwn(table, key) ? table[key] : null);
const str = (v, max = 400) => (typeof v === "string" ? v.slice(0, max) : "");
const count = (v) => (Number.isInteger(v) && v > 0 ? v : 0);
const list = (v) => (Array.isArray(v) ? v : []);

export function roleName(role) {
  return own(ROLE_LABELS, role) || str(role, 30);
}

export function item(raw) {
  const href = isUuid(raw?.case_id) ? `/cases/${raw.case_id}` : isUuid(raw?.task_id) ? `/tasks/${raw.task_id}` : null;
  return { title: str(raw?.title, 200), role: roleName(raw?.role), at: str(raw?.at, 40), note: str(raw?.note), href };
}

function part(raw) {
  return { total: count(raw?.total), items: list(raw?.items).map(item).filter((i) => i.title) };
}

export function teamView(body) {
  if (!body || typeof body !== "object") return null;
  const agents = list(body.agents).filter((a) => isUuid(a?.id)).map((a) => {
    const [label, tone] = own(STATES, a.state) || STATES.idle;
    return { id: a.id, role: roleName(a.role), state: a.state, label, tone, now: str(a.now, 200), runs: count(a.runs_today), lastAt: str(a.last_at, 40) };
  });
  const doing = part(body.doing);
  doing.items = doing.items.map((i) => ({ ...i, note: i.note === "running" ? "đang làm" : "chờ tới lượt" }));
  return {
    agents, doing, done: part(body.done),
    stuck: { ...part(body.stuck), noBudget: list(body.stuck?.no_budget).map(roleName).filter(Boolean) },
    decide: list(body.decide).filter((d) => own(DECIDE, d?.key) && count(d.count))
      .map((d) => ({ key: d.key, count: d.count, label: DECIDE[d.key][0], href: DECIDE[d.key][1] })),
    feed: list(body.feed).map(item).filter((i) => i.title),
  };
}

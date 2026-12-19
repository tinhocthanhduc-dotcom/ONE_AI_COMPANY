// ONE-185 (CC1): CEO Command Center on the home page. Plain view data from GET /org/command-center; every
// number links to the list of Việc it counts (/cases?view=…). React renders the strings as text.
import { isUuid } from "./api.mjs";
import { formatVnd, text } from "./report.mjs";

const int = (v) => (Number.isInteger(v) && v >= 0 ? v : null);
const pct = (v) => (Number.isInteger(v) && v >= 0 ? Math.min(v, 999) : null);
const DEPARTMENT = /^[a-z][a-z_]{0,29}$/;

// The body, or null when the API answered something else.
export function commandCenter(res) {
  const b = res?.status === 200 && res.body && typeof res.body === "object" ? res.body : null;
  return b && b.cases && typeof b.cases === "object" ? b : null;
}

// One tile per state, in the order the owner acts on them: what needs me, what is late, then the rest.
export function stateTiles(cc) {
  const c = cc?.cases || {};
  const tiles = [
    { key: "exception", label: "Chờ anh/chị xử lý", note: "Quá hạn 3 lần, việc dừng chờ chủ", view: "exceptions", tone: "danger" },
    { key: "overdue", label: "Quá hạn", note: "Bước hiện tại đã qua hạn", view: "overdue", tone: "danger" },
    { key: "accept", label: "Chờ nghiệm thu", note: "Đã làm xong, người giao kiểm", view: "accept", tone: "warn" },
    { key: "unassigned", label: "Chưa giao", note: "Chưa có người phụ trách", view: "unassigned", tone: "warn" },
    { key: "doing", label: "Đang làm", note: "Người hoặc agent đang làm", view: "doing", tone: "" },
    { key: "waiting", label: "Hệ thống đang chờ", note: "Chờ khách trả tiền, hẹn, dữ liệu", view: "waiting", tone: "" },
  ];
  return tiles.map((t) => {
    const value = int(c[t.key]);
    return { ...t, value, href: `/cases?view=${t.view}`, tone: value ? t.tone : "" };
  });
}

// "Xong 12 việc tháng này · 40% số việc" (completion of work, not the goal).
export function doneLine(cc) {
  const done = int(cc?.cases?.done_month);
  const open = int(cc?.cases?.open);
  if (done === null || open === null) return "";
  const p = pct(cc.cases.percent);
  return `Đang mở ${open} việc · xong ${done} việc tháng này${p !== null ? ` (${p}% số việc)` : ""}`;
}

// Departments with work, most overdue first (the API sorts); each links to its open list.
export function departmentRows(cc) {
  const rows = Array.isArray(cc?.departments) ? cc.departments : [];
  return rows.filter((d) => typeof d?.key === "string" && DEPARTMENT.test(d.key)).slice(0, 13).map((d) => ({
    key: d.key,
    name: text(d.name) || d.key,
    open: int(d.open) ?? 0,
    overdue: int(d.overdue) ?? 0,
    exception: int(d.exception) ?? 0,
    // ONE-198 (A4): late but still followed by ONE (reminder, CEO), apart from those already waiting for the owner.
    late: int(d.late) ?? Math.max((int(d.overdue) ?? 0) - (int(d.exception) ?? 0), 0),
    done: int(d.done_month) ?? 0,
    percent: pct(d.percent),
    href: `/cases?view=open&department=${d.key}`,
  }));
}

const NEED_STATE = { exception: "Chờ chủ xử lý", accept: "Chờ anh/chị nghiệm thu" };

export function needRows(cc) {
  const rows = Array.isArray(cc?.needs_you) ? cc.needs_you : [];
  return rows.filter((r) => isUuid(r?.id) && NEED_STATE[r.state]).map((r) => ({
    id: r.id,
    title: text(r.title) || "(không tên)",
    state: NEED_STATE[r.state],
    meta: [text(r.department_name), text(r.step_title)].filter(Boolean).join(" · "),
    overdue: r.overdue === true,
    danger: r.state === "exception",
  }));
}

// The month's goal: revenue so far against the owner's goal, KPIs behind; money figures as text.
export function goalView(cc) {
  const g = cc?.goals && typeof cc.goals === "object" ? cc.goals : null;
  if (!g) return null;
  const r = g.revenue || {};
  const target = int(r.target_minor);
  const actual = int(r.actual_minor);
  const projected = int(r.projected_minor);
  const s = g.kpi_status || {};
  const behind = Array.isArray(g.behind) ? g.behind.filter((k) => typeof k?.title === "string").slice(0, 5) : [];
  return {
    month: typeof g.month === "string" ? g.month : "",
    hasGoal: target !== null,
    percent: target !== null ? pct(r.percent) : null,
    revenue: actual !== null ? formatVnd(actual) : "–",
    target: target !== null ? formatVnd(target) : "",
    projected: projected !== null ? formatVnd(projected) : "",
    behindGoal: r.status === "behind",
    onTrack: int(s.on_track) ?? 0,
    behindCount: int(s.behind) ?? 0,
    behind: behind.map((k) => ({ key: text(k.key), title: text(k.title), dept: text(k.department_name) })),
    debt: int(g.receivables_overdue_minor) !== null ? formatVnd(g.receivables_overdue_minor) : "–",
    hasDebt: int(g.receivables_overdue_minor) > 0,
  };
}

// ONE-186: the owner's requests whose Việc are all closed, waiting for his decision.
export function requestRows(cc) {
  const r = cc?.requests_review;
  const rows = Array.isArray(r?.items) ? r.items.filter((x) => isUuid(x?.id)) : [];
  return { total: int(r?.total) ?? 0, rows: rows.map((x) => ({ id: x.id, title: text(x.title) || "(không tên)" })) };
}

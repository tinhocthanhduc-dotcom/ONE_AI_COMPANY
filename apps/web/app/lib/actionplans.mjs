// ONE-239: ONE's plans that wait for the owner before the apps see them (GET /org/action-plans). Pure helpers, tested in
// actionplans239.test.mjs. The API is the authority on every id and on what can still be approved.
import { isUuid } from "./api.mjs";
import { CHANNEL_LABELS, SKIP_REASONS } from "./contentplan.mjs";
import { oneOf } from "./forms.mjs";
import { formatVnd, number, text } from "./report.mjs";

export const MAX_ITEMS = 500;
const DAY = /^\d{4}-\d{2}-\d{2}$/;
const CLASH = { busy: "App đã tự xếp bài kênh này trong ngày, giao thêm dễ bị bỏ", off: "App đang tắt nhận loại việc này từ ONE" };
const STATUS = { approved: "Đã duyệt", rejected: "Không duyệt", expired: "Quá hạn, đã bỏ" };
const list = (v) => (Array.isArray(v) ? v : []);
const count = (v) => (Number.isInteger(v) && v > 0 ? v : 0);
const vnDay = (v) => (DAY.test(v ?? "") ? `${v.slice(8)}/${v.slice(5, 7)}` : "");

export function planTitle(p) {
  const day = DAY.test(p?.period_start ?? "") ? p.period_start : "";
  if (p?.kind === "month") return `Kế hoạch tháng ${day.slice(5, 7)}/${day.slice(0, 4)}`;
  return `Giao bù tuần ${vnDay(day)}`;
}

function amount(t) {
  return t?.unit === "vnd" ? formatVnd(t.target) : number(t?.target);
}

// Items by channel, in the order of the content calendar; a line whose day has passed is shown without a tick box
// because approving cannot hand it over any more.
function channels(items, today) {
  return Object.entries(CHANNEL_LABELS).map(([key, label]) => ({
    key, label,
    items: items.filter((i) => i.channel === key).map((i) => ({
      id: i.id, day: vnDay(i.planned_on), topic: text(i.topic), past: i.planned_on < today,
      note: [text(i.key_message), i.broadcast === true ? "gửi broadcast" : ""].filter(Boolean).join(" · "),
      // ONE-240: the app would drop or not take this line, so it starts unticked.
      clash: Object.hasOwn(CLASH, i.clash ?? "") ? CLASH[i.clash] : null,
    })),
  })).filter((c) => c.items.length);
}

// "app không làm 4 mục (3 lịch app đã đủ bài, 1 người dùng app bỏ)", or "".
function appDropped(by) {
  const rows = Object.entries(by && typeof by === "object" ? by : {}).filter(([, n]) => count(n));
  if (!rows.length) return "";
  const why = rows.map(([k, n]) => `${n} ${Object.hasOwn(SKIP_REASONS, k) ? SKIP_REASONS[k] : "chưa rõ lý do"}`).join(", ");
  return `app không làm ${rows.reduce((s, [, n]) => s + n, 0)} mục (${why})`;
}

export function plansView(res, today) {
  const b = res?.status === 200 && res.body && typeof res.body === "object" ? res.body : null;
  if (!b) return null;
  const pending = list(b.pending).filter((p) => isUuid(p?.id)).map((p) => {
    const items = list(p.items).filter((i) => isUuid(i?.id)).slice(0, MAX_ITEMS);
    return {
      id: p.id, title: planTitle(p), until: vnDay(p.expires_on), lastDay: p.expires_on === today, late: p.expires_on < today,
      total: items.length, channels: channels(items, today),
      targets: list(p.targets).map((t) => ({ name: text(t?.name) || "(chưa có tên)", title: text(t?.title), amount: amount(t) })),
    };
  });
  const recent = list(b.recent).filter((p) => isUuid(p?.id)).map((p) => ({
    id: p.id, title: planTitle(p), status: STATUS[p.status] || text(p.status),
    detail: p.status === "approved"
      ? [`giao app ${count(p.handed)} mục`, count(p.dropped) ? `bỏ ${p.dropped} mục` : "", appDropped(p.app_dropped), p.with_targets === true ? "có chỉ tiêu nhân viên" : ""].filter(Boolean).join(", ")
      : "không giao app việc nào",
  }));
  return { pending, recent, autoOff: b.auto_plan === false };
}

// { plan, body } of the decide form, or { error }: "plan_pick" when approving with nothing ticked.
export function decideRequest(form) {
  const plan = form.get("plan_id");
  const decision = oneOf(form, "decision", ["approve", "reject"]);
  if (!isUuid(plan) || !decision) return { error: "input" };
  if (decision === "reject") return { plan, body: { decision } };
  const items = form.getAll("item");
  const targets = form.get("targets") === "1";
  if (items.length > MAX_ITEMS || !items.every(isUuid) || new Set(items).size !== items.length) return { error: "input" };
  if (!items.length && !targets) return { error: "plan_pick" };
  return { plan, body: { decision, items, targets } };
}

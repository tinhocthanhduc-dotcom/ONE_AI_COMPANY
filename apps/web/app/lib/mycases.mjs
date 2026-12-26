// ONE-145: Việc của tôi, grouped by deadline (mẫu anh duyệt 12/12). Pure helpers, tested in my145.test.mjs.

// Short names of the kind of work, by process; anything else shows the process title from the API.
export const KINDS = {
  inquiry: "Khách hỏi", quote: "Báo giá", collect: "Thu nợ", repurchase: "Mua lại", prospect: "Tìm khách",
  review_ask: "Xin đánh giá", app_task: "Việc từ app", ad_plan: "Quảng cáo", one_lead: "Khách của ONE",
  one_billing: "Thu tiền ONE", manual: "Việc giao tay",
  restock: "Nhập hàng", repair_quote: "Báo giá sửa", repair_pickup: "Trả máy", repair_late: "Phiếu trễ", warranty_end: "Bảo hành",
};

export function kindLabel(c) {
  const key = typeof c?.process_key === "string" ? c.process_key : "";
  if (Object.hasOwn(KINDS, key)) return KINDS[key];
  return typeof c?.process_title === "string" && c.process_title ? c.process_title : "Việc khác";
}

// Deadline groups, most urgent first. A case sits in exactly one group.
export const GROUPS = [
  { key: "over", title: "Quá hạn" },
  { key: "today", title: "Hạn hôm nay" },
  { key: "new", title: "Mới giao, cần nhận" },
  { key: "later", title: "Sắp tới" },
];

// Tabs at the top of the page (?xem=): each is a set of groups.
export const TABS = [
  { key: "now", label: "Cần làm ngay", hint: "Quá hạn và hạn hôm nay", groups: ["over", "today"] },
  { key: "new", label: "Mới giao", hint: "Chưa nhận", groups: ["new"] },
  { key: "later", label: "Sắp tới", hint: "Hạn từ ngày mai", groups: ["later"] },
  { key: "all", label: "Tất cả", hint: "Mọi việc đang mở", groups: ["over", "today", "new", "later"] },
];

const DAY = 86400000;
const VN = 7 * 3600000;
const vnDay = (ms) => Math.floor((ms + VN) / DAY);

function dueMs(c) {
  const ms = typeof c?.step_due_at === "string" ? Date.parse(c.step_due_at) : NaN;
  return Number.isFinite(ms) ? ms : null;
}

export function groupOf(c, now) {
  const due = dueMs(c);
  if (c?.overdue === true || (due !== null && due < now)) return "over";
  if (due !== null && vnDay(due) === vnDay(now)) return "today";
  if (c?.accepted !== true) return "new";
  return "later";
}

const pad = (n) => String(n).padStart(2, "0");

// The deadline in words: "Quá hạn 2 ngày", "Còn 3 giờ", "Hạn 14/12 09:57", "Không có hạn".
export function dueText(c, now) {
  const due = dueMs(c);
  if (due === null) return c?.overdue === true ? "Quá hạn" : "Không có hạn";
  const diff = due - now;
  if (diff < 0) {
    const late = -diff;
    if (late >= DAY) return `Quá hạn ${Math.floor(late / DAY)} ngày`;
    if (late >= 3600000) return `Quá hạn ${Math.floor(late / 3600000)} giờ`;
    return `Quá hạn ${Math.max(1, Math.floor(late / 60000))} phút`;
  }
  if (vnDay(due) === vnDay(now)) {
    if (diff >= 3600000) return `Còn ${Math.floor(diff / 3600000)} giờ`;
    return `Còn ${Math.max(1, Math.floor(diff / 60000))} phút`;
  }
  const d = new Date(due + VN);
  const at = `${pad(d.getUTCDate())}/${pad(d.getUTCMonth() + 1)} ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}`;
  // Already late once (reminded), with a new deadline later: say both (ONE-151).
  return c?.overdue === true ? `Quá hạn · hạn mới ${at}` : `Hạn ${at}`;
}

// Which tab and kind to show. An unknown ?xem= falls back to "now" when it has work, else "all";
// an unknown ?loai= (or one with no case) shows every kind.
export function pickView(open, xem, loai, now) {
  const counts = Object.fromEntries(TABS.map((t) => [t.key, 0]));
  for (const c of open) {
    const g = groupOf(c, now);
    for (const t of TABS) if (t.groups.includes(g)) counts[t.key] += 1;
  }
  const tab = TABS.some((t) => t.key === xem) ? xem : (counts.now ? "now" : "all");
  const groups = TABS.find((t) => t.key === tab).groups;
  const inTab = open.filter((c) => groups.includes(groupOf(c, now)));
  const kinds = [];
  for (const c of inTab) {
    const key = typeof c.process_key === "string" ? c.process_key : "";
    const found = kinds.find((k) => k.key === key);
    if (found) found.count += 1;
    else kinds.push({ key, label: kindLabel(c), count: 1 });
  }
  const kind = kinds.some((k) => k.key === loai && /^[a-z][a-z0-9_]{0,39}$/.test(k.key)) ? loai : "";
  const shown = inTab.filter((c) => !kind || c.process_key === kind);
  return {
    tab, kind, counts, kinds, total: inTab.length,
    groups: GROUPS.filter((g) => groups.includes(g.key))
      .map((g) => ({ ...g, cases: shown.filter((c) => groupOf(c, now) === g.key) }))
      .filter((g) => g.cases.length),
  };
}

// Link for a tab or a kind chip; keeps the other choice.
export function viewHref(tab, kind) {
  const q = new URLSearchParams();
  if (tab) q.set("xem", tab);
  if (kind) q.set("loai", kind);
  const s = q.toString();
  return s ? `/my?${s}` : "/my";
}

// "tel:" link for a phone shown on a case (digits and a leading + only), or "" when it is not a phone.
export function telHref(phone) {
  if (typeof phone !== "string") return "";
  const digits = phone.replace(/[\s.()-]/g, "");
  return /^\+?\d{8,15}$/.test(digits) ? `tel:${digits}` : "";
}

// The time the page is drawn (server side; a fresh value on every request because the page is dynamic).
export function pageTime() {
  return Date.now();
}

// The case title without a leading "<kind>: " when the kind pill already says it ("Thu nợ: Công ty A" → "Công ty A").
export function shortTitle(c) {
  const title = typeof c?.title === "string" ? c.title : "";
  const prefix = `${kindLabel(c)}: `;
  return title.startsWith(prefix) && title.length > prefix.length ? title.slice(prefix.length) : title;
}

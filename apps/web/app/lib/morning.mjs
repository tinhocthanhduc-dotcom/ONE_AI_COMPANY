// ONE-222: "Duyệt buổi sáng" (owner only), from GET /org/morning. Plain view data and the approve request; the API is
// the authority on every id. React renders the strings as text.
import { isUuid } from "./api.mjs";
import { MAX_DECIDE } from "./aistaff.mjs";
import { appLink } from "./apps.mjs";
import { ROLE_LABELS, oneOf } from "./forms.mjs";
import { text } from "./report.mjs";
import { MAX_LINES, amount as restockAmount } from "./restock.mjs";
import { qty } from "./stock.mjs";

const int = (v) => (Number.isInteger(v) && v > 0 ? v : 0);
const list = (v) => (Array.isArray(v) ? v : []);
const join = (...parts) => parts.filter(Boolean).join(" · ");
const byName = (v) => ROLE_LABELS[v] || text(v);

// One entry per list of the page, in the order it is read. `row` gives the lines of one item.
export const SECTIONS = {
  posts: {
    title: "Bài đăng chờ duyệt", button: "Duyệt các bài đã chọn", moreHref: "/cases?department=marketing",
    note: "ONE không giữ nội dung bài: mở bài trong app xem trước rồi mới chọn. Duyệt xong app đăng theo lịch của app.",
    row: (i) => ({ href: `/cases/${i.id}`, meta: join(text(i.app), i.overdue === true && "quá hạn"),
      open: appLink(i.link), warn: text(i.failed) ? `Lần duyệt trước chưa xong: ${text(i.failed)}` : "" }),
  },
  accept: {
    title: "Việc chờ nghiệm thu", button: "Nghiệm thu các việc đã chọn", moreHref: "/cases?view=accept",
    note: "Việc chưa ghi kết quả thì không chọn sẵn. Muốn trả lại làm tiếp thì mở Việc.",
    row: (i) => ({ href: `/cases/${i.id}`, meta: join(text(i.department_name), i.overdue === true && "quá hạn"),
      body: text(i.result) ? `${byName(i.by) ? `${byName(i.by)}: ` : ""}${text(i.result)}` : "", warn: text(i.result) ? "" : "Chưa ghi kết quả" }),
  },
  requests: {
    title: "Yêu cầu giao phòng ban đã xong", button: "Nghiệm thu các yêu cầu đã chọn", moreHref: "/requests",
    note: "Yêu cầu có Việc bị hủy thì không chọn sẵn. Muốn làm thêm thì mở yêu cầu.",
    row: (i) => {
      const works = list(i.works).filter((w) => w && typeof w === "object");
      return { href: `/requests/${i.id}`, meta: `${works.filter((w) => w.done === true).length}/${works.length} việc xong`,
        works: works.map((w) => `${text(w.title)}${w.done === true ? "" : " (đã hủy)"}${text(w.result) ? `: ${text(w.result)}` : ""}`), warn: "" };
    },
  },
  subtasks: {
    title: "Việc CEO đề xuất giao cho agent", button: "Duyệt các việc đã chọn", moreHref: "/approvals?type=task",
    note: "Duyệt thì agent bắt đầu làm, có tốn tiền AI. Muốn từ chối thì mở trang Chờ duyệt.",
    row: (i) => ({ href: `/approvals?type=task#${i.id}`, meta: i.role_key ? `Giao cho ${byName(i.role_key)}` : "", body: text(i.brief), warn: "" }),
  },
  // ONE-226: the id is the list's; a list that changed since the page was opened stays.
  restock: {
    title: "Đề xuất nhập hàng", button: "Duyệt nhập các đề xuất đã chọn", moreHref: "/restock",
    note: "Duyệt đúng số lượng đang hiện; muốn sửa số lượng hoặc bỏ bớt mã thì mở Việc. Nhân viên đặt hàng sau khi anh/chị duyệt.",
    row: (i) => ({ href: isUuid(i.case_id) ? `/cases/${i.case_id}` : "/restock", meta: `Khoảng ${restockAmount(i.total_minor, i.unpriced)}`,
      works: list(i.lines).slice(0, MAX_LINES).map((l) => `${join(text(l?.code), text(l?.label))} × ${qty(l?.quantity)}${Number.isInteger(l?.days_left) ? ` (còn ${l.days_left} ngày bán)` : ""}`), warn: "" }),
  },
};

export function morningView(res) {
  const b = res?.status === 200 && res.body && typeof res.body === "object" ? res.body : null;
  if (!b) return null;
  const sections = Object.entries(SECTIONS).map(([kind, s]) => {
    const items = list(b[kind]?.items).filter((i) => isUuid(i?.id)).slice(0, MAX_DECIDE)
      .map((i) => ({ id: i.id, title: text(i.title) || "(không tên)", checked: i.checked === true, ...s.row(i) }));
    const total = Math.max(int(b[kind]?.total), items.length);
    return { kind, title: s.title, button: s.button, note: s.note, moreHref: s.moreHref, items, total,
      more: total - items.length, withApp: int(b[kind]?.with_app) };
  }).filter((s) => s.total || s.withApp);
  return { sections, total: sections.reduce((n, s) => n + s.total, 0), others: int(b.others), plans: int(b.plans), exceptions: int(b.exceptions) };
}

export function approveRequest(form) {
  const kind = oneOf(form, "kind", Object.keys(SECTIONS));
  const ids = form.getAll("id");
  if (!kind || ids.length === 0 || ids.length > MAX_DECIDE || !ids.every(isUuid) || new Set(ids).size !== ids.length) return null;
  return ["/org/morning/approve", { kind, ids }];
}

// Say when some of the ticked items stayed, so nothing looks approved when it is not.
export function approveOk(body) {
  if (!int(body?.done)) return "morning_none";
  return int(body?.skipped) ? "morning_some" : "morning_ok";
}

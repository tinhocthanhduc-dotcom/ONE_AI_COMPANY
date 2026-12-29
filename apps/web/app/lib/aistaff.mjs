// ONE-139: "AI làm thay" (owner only; the API is the authority). AI prepares messages from fixed templates; the owner
// sends them himself (phone/Zalo) and marks them sent. Nothing here sends anything outside ONE.
import { isUuid } from "./api.mjs";
import { field, oneOf, uuid } from "./forms.mjs";
import { WORDING_OPS } from "./wordings.mjs";

export const DEPARTMENTS = ["finance", "sales", "customer_care", "marketing", "operations", "strategy", "product", "engineering", "auditor"];
export const WORK_ONLY = DEPARTMENTS.slice(5); // ONE-223: these only do internal work given to them
export const MAX_DECIDE = 50;
export const MAX_BODY = 1500;
// ONE-153: where a message handed to the app's Zalo stands (from the API).
export const ZALO_STATE = {
  queued: "Đang chờ app gửi Zalo",
  claimed: "App đang gửi Zalo",
  no_chat: "Khách chưa gắn Zalo ở app: anh/chị tự gửi",
  failed: "App gửi Zalo lỗi: anh/chị tự gửi hoặc gửi lại",
  // ONE-240: the app left it unsent on purpose.
  app_sent: "App chưa gửi: app hoặc nhân viên vừa nhắn khách này trong 7 ngày, nên để sau",
  app_off: "App chưa gửi: đang tắt nhận tin ONE giao trong app Bán hàng",
  over_cap: "App chưa gửi: đã đủ số tin ONE giao trong ngày, mai gửi lại",
};
// ONE-149: A+ rules (GOVERNANCE v0.5). Limits mirror the API (autonomy.py); the API is the authority.
export const AUTO = { maxAmount: 5_000_000, maxDaily: 200, maxDays: 30, firstHour: 8, lastHour: 20 };
// ONE-225: a rule only records (dry_run, the default) or really sends by Zalo through the connected sales app.
export const CHANNEL = { dry_run: "Chạy thử (chỉ ghi lại)", app_zalo: "Gửi thật qua Zalo" };
export const ZALO_PROBLEM = {
  no_app: "Chưa có app nào kết nối được phép gửi tin.",
  many_apps: "Đang có nhiều app cùng được phép gửi tin; chỉ để một app.",
  no_source: "App gửi tin chưa gắn với nguồn dữ liệu khách ở trang App kết nối.",
  app_old: "App bán hàng chưa báo về khách phàn nàn hay xin ngừng nhận tin trong 1 giờ qua. Cập nhật app hoặc kiểm tra app có đang chạy.",
};
// What became of a message a sending rule took.
export function autoSent(t) {
  if (t?.mode === "dry_run") return "Chạy thử (chưa gửi)";
  return { queued: "Đang chờ app gửi Zalo", claimed: "App đang gửi Zalo", sent: "Đã gửi qua Zalo", no_chat: "Chưa gửi: khách chưa gắn Zalo",
    failed: "Gửi Zalo lỗi", skipped: "App không gửi (vừa nhắn khách, tắt nhận hoặc đủ số tin)", cancelled: "Đã rút lại, chưa gửi" }[t?.zalo] || "Chưa rõ kết quả gửi";
}

function int(f, name, lo, hi) {
  const v = f.get(name);
  if (typeof v !== "string" || !/^\d{1,9}$/.test(v.trim())) return null;
  const n = Number(v.trim());
  return n >= lo && n <= hi ? n : null;
}

export const OPS = {
  department: (f) => {
    const department = oneOf(f, "department", DEPARTMENTS);
    const on = oneOf(f, "enabled", ["1", "0"]);
    if (!department || !on) return null;
    return ["/org/agent-staff/departments", { department, enabled: on === "1" }, on !== "1" ? "ai_off" : WORK_ONLY.includes(department) ? "ai_on_work" : "ai_on"];
  },
  decide: (f) => {
    const decision = oneOf(f, "decision", ["sent", "skip", "zalo"]);
    const ids = f.getAll("id");
    if (!decision || ids.length === 0 || ids.length > MAX_DECIDE || !ids.every(isUuid) || new Set(ids).size !== ids.length) return null;
    // ONE-195 (A1): the ticked messages go through the app's Zalo at once (saved text); the others stay here.
    if (decision === "zalo") return ["/org/agent-staff/drafts/zalo", { ids }, "ai_zalo_many"];
    return ["/org/agent-staff/drafts/decide", { ids, decision }, decision === "sent" ? "ai_sent" : "ai_skip"];
  },
  // ONE-146: the owner rewrites one message, or has AI write it again from today's data.
  edit: (f) => {
    const id = uuid(f, "draft");
    const body = field(f, "body", MAX_BODY);
    return id && body ? [`/org/agent-staff/drafts/${id}/edit`, { body }, "ai_edited"] : null;
  },
  redraft: (f) => {
    const id = uuid(f, "draft");
    return id ? [`/org/agent-staff/drafts/${id}/redraft`, {}, "ai_redrafted"] : null;
  },
  // ONE-153: the owner approves this one message to go out through the sending app's Zalo (the app sends it, ONE
  // records the result), or takes it back before the app took it.
  // Review #324 L1: the text in the box goes along; a changed text is saved first, so the customer gets what the owner saw.
  zalo: (f) => {
    const id = uuid(f, "draft");
    const body = field(f, "body", MAX_BODY);
    return id && body ? [`/org/agent-staff/drafts/${id}/zalo`, { body }, "ai_zalo"] : null;
  },
  "zalo-cancel": (f) => {
    const id = uuid(f, "draft");
    return id ? [`/org/agent-staff/drafts/${id}/zalo-cancel`, {}, "ai_zalo_back"] : null;
  },
  // ONE-149: propose a rule (it goes to Chờ duyệt), pause one rule, or stop every rule at once.
  rule: (f) => {
    const kind = oneOf(f, "kind", ["collect_remind"]);
    const daily = int(f, "daily_limit", 1, AUTO.maxDaily);
    const cap = int(f, "max_amount_minor", 1, AUTO.maxAmount);
    const from = int(f, "send_from_hour", AUTO.firstHour, AUTO.lastHour - 1);
    const to = int(f, "send_to_hour", AUTO.firstHour + 1, AUTO.lastHour);
    const days = int(f, "valid_days", 1, AUTO.maxDays);
    const channel = f.has("channel") ? oneOf(f, "channel", Object.keys(CHANNEL)) : "dry_run";
    if (!kind || !channel || daily === null || cap === null || from === null || to === null || days === null || from >= to) return null;
    return ["/org/autonomy/rules", { kind, channel, daily_limit: daily, max_amount_minor: cap,
      send_from_hour: from, send_to_hour: to, valid_days: days }, "auto_proposed"];
  },
  pause: (f) => {
    const id = uuid(f, "rule");
    return id ? [`/org/autonomy/rules/${id}/pause`, {}, "auto_paused"] : null;
  },
  stop_all: () => ["/org/autonomy/stop-all", {}, "auto_stopped"],
  ...WORDING_OPS, // ONE-229
};

// ONE-195 (A1): after "Gửi qua Zalo các tin đã chọn", say when some messages stayed with the owner.
export function zaloManyOk(ok, body) {
  if (ok !== "ai_zalo_many") return ok;
  const skipped = body && typeof body === "object" && body.skipped && typeof body.skipped === "object" ? body.skipped : {};
  const left = Object.values(skipped).reduce((a, v) => a + (Number.isInteger(v) && v > 0 ? v : 0), 0);
  if (!left) return ok;
  return Number.isInteger(body.queued) && body.queued > 0 ? "ai_zalo_some" : "ai_zalo_none";
}

// ONE-200 (#407 I1): how many messages "Chọn tất cả" ticks (same rule as the checkboxes: first MAX_DECIDE shown, not held by the app).
export function prechecked(list, all, held) {
  if (!all || !Array.isArray(list)) return 0;
  return list.slice(0, MAX_DECIDE).filter((d) => !held(d)).length;
}

// ONE-200 (#407 I1): the bulk Zalo button says how many messages are ticked when the page ticked them.
export function zaloManyLabel(n) {
  return Number.isInteger(n) && n > 0 ? `Gửi qua Zalo ${n} tin đã chọn` : "Gửi qua Zalo các tin đã chọn";
}

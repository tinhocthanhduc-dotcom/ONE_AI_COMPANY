// ONE-161: "Tin gửi đi" page helpers. The API is the authority (owner only switches; kinds checked there too);
// this refuses obviously wrong input and turns codes into words.
export const MASTER = "customer_all";
export const KINDS = ["debt_reminder", "repurchase", "other_message", "oa_broadcast", "zns_debt", "zns_repair_done",
  "zns_followup", "zns_order_confirm", "morning_brief", "morning_brief_backup"];

export const STATUS = {
  sent: ["Đã gửi", "state-ok"],
  queued: ["Chờ gửi", "state-busy"],
  sending: ["Đang gửi", "state-busy"],
  held: ["Tạm giữ", "state-warn"],
  failed: ["Lỗi", "state-bad"],
  blocked: ["Bị chặn", ""],
  cancelled: ["Đã hủy", ""],
};

// Filter chips: key -> [label, statuses in it].
export const FILTERS = {
  all: ["Tất cả", null],
  sent: ["Đã gửi", ["sent"]],
  queued: ["Chờ gửi", ["queued", "sending", "held"]],
  failed: ["Lỗi", ["failed"]],
  blocked: ["Bị chặn / hủy", ["blocked", "cancelled"]],
};

export const REASONS = {
  switch_off: "Loại tin đang tạm dừng",
  no_chat: "Khách chưa nhắn Zalo Bot nên app không gửi được",
  app_error: "App gửi Zalo không được",
  app_sent: "App hoặc nhân viên vừa nhắn khách này trong 7 ngày",
  app_off: "App Bán hàng đang tắt nhận tin ONE giao",
  over_cap: "Đã đủ số tin ONE giao trong ngày",
  rule_7d: "Khách đã nhận 1 tin trong 7 ngày",
  out_of_hours: "Ngoài giờ gửi (8–20h)",
  holdout: "Khách thuộc nhóm đối chứng",
  zalo_error: "Zalo báo lỗi",
  no_template: "Mẫu ZNS chưa được Zalo duyệt",
  no_phone: "Khách không có số điện thoại",
};

export const CHANNELS = { zalo_bot: "Zalo Bot", zns: "ZNS", zalo_oa: "Zalo OA", zalo: "Zalo", email: "Email" };

export function filterKey(value) {
  return typeof value === "string" && Object.hasOwn(FILTERS, value) ? value : "all";
}

export function reason(code) {
  if (typeof code !== "string" || !code) return "";
  return Object.hasOwn(REASONS, code) ? REASONS[code] : "Lý do khác";
}

// Form -> API body {kind, enabled}, or null.
export function switchBody(form) {
  const kind = form.get("kind");
  const enabled = form.get("enabled");
  if (typeof kind !== "string" || (kind !== MASTER && !KINDS.includes(kind))) return null;
  if (enabled !== "1" && enabled !== "0") return null;
  return { kind, enabled: enabled === "1" };
}

export function pick(rows, key) {
  const statuses = FILTERS[filterKey(key)][1];
  const list = Array.isArray(rows) ? rows : [];
  return statuses ? list.filter((r) => statuses.includes(r?.status)) : list;
}

export function countBy(rows) {
  const out = {};
  for (const [key, [, statuses]] of Object.entries(FILTERS)) {
    out[key] = statuses ? rows.filter((r) => statuses.includes(r?.status)).length : rows.length;
  }
  return out;
}

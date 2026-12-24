// Turn stored agent reports (untrusted model output) into plain view data.
// Everything returned is a string, number or array of them; React renders it as text.
const MAX_TEXT = 5000;

export function text(value) {
  if (value === null || value === undefined) return "";
  return String(typeof value === "object" ? JSON.stringify(value) : value).slice(0, MAX_TEXT);
}

export function number(value) {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

// Only absolute http(s) links without credentials are clickable; anything else is shown as text.
export function safeHttpUrl(value) {
  if (typeof value !== "string" || value.length > 500 || /\s/.test(value)) return null;
  try {
    const url = new URL(value);
    if ((url.protocol !== "http:" && url.protocol !== "https:") || url.username || url.password) return null;
    return url.href;
  } catch {
    return null;
  }
}

export function formatVnd(minor) {
  const value = number(minor);
  return value === null ? "ẩn" : `${new Intl.NumberFormat("vi-VN").format(value)} đ`;
}

const list = (value) => (Array.isArray(value) ? value.slice(0, 50) : []);

function research(report) {
  const sources = list(report.sources).map((s) => ({ id: text(s?.id), title: text(s?.title), url: text(s?.url), href: safeHttpUrl(s?.url) }));
  return {
    title: text(report.question),
    summary: text(report.summary),
    items: list(report.findings).map((f) => ({ label: text(f?.claim), detail: `Nguồn: ${list(f?.source_ids).map(text).join(", ")}` })),
    sources,
    notes: list(report.open_questions).map(text),
    badge: `Độ tin cậy: ${text(report.confidence)} · nguồn chưa kiểm chứng`,
  };
}

function ceoPlan(report) {
  return {
    title: text(report.goal),
    summary: text(report.rationale),
    items: list(report.subtasks).map((s) => ({ label: text(s?.title), detail: `${text(s?.role_key)} · ưu tiên ${text(s?.priority)} · ${text(s?.brief)}` })),
    sources: [], notes: [], badge: "Kế hoạch CEO · mỗi task con chờ duyệt",
  };
}

// ONE-211: one agent's verdict on another agent's work.
const VERDICTS = { pass: "Đạt", redo: "Chưa đạt, cần sửa", person: "Cần người làm" };
function workCheck(report) {
  return {
    title: VERDICTS[report.verdict] || text(report.verdict),
    summary: text(report.summary),
    items: [], sources: [], notes: report.feedback ? [`Cần sửa: ${text(report.feedback)}`] : [],
    badge: `Kiểm chéo giữa agent · lần ${text(report.round)}`,
  };
}

function finance(report) {
  return {
    title: `Chi phí AI ${text(report.period?.from)} → ${text(report.period?.to)}`,
    summary: text(report.summary),
    items: list(report.observations).map((o) => ({ label: `${text(o?.metric)} = ${text(o?.value)}`, detail: text(o?.comment) })),
    sources: [],
    notes: [...list(report.risks).map((r) => `Rủi ro: ${text(r)}`), ...list(report.recommendations).map((r) => `Đề xuất: ${text(r)}`)],
    badge: `Độ tin cậy: ${text(report.confidence)} · số liệu do hệ thống tính`,
  };
}

function audit(report) {
  const flags = report.flags && typeof report.flags === "object" ? Object.keys(report.flags).slice(0, 50).map(text) : [];
  return {
    title: `Kiểm soát nội bộ ${text(report.period?.from)} → ${text(report.period?.to)}`,
    summary: text(report.summary),
    items: list(report.findings).map((f) => ({
      label: `[${text(f?.severity)}] ${text(f?.title)}`,
      detail: `${text(f?.detail)} (${list(f?.evidence).map((e) => `${text(e?.metric)} = ${text(e?.value)}`).join(", ")})`,
    })),
    sources: [],
    notes: list(report.recommendations).map((r) => `Đề xuất: ${text(r)}`),
    badge: `Kết luận: ${text(report.overall)} · cờ: ${flags.length ? flags.join(", ") : "không"}`,
  };
}

const SALES_KINDS = { due: "đã đến hạn", upcoming: "sắp đến hạn", lapsed: "lâu không mua" };

function leadReplies(report) {
  const items = list(report.drafts).map((d) => ({
    label: `${text(d?.customer_name) || "(không tên)"} · gói ${text(d?.plan_code)} · ${formatVnd(d?.plan_price_minor)}/tháng`,
    detail: [d?.subject ? `Tiêu đề: ${text(d.subject)}` : "", text(d?.message), d?.next_step ? `Bước tiếp: ${text(d.next_step)}` : ""]
      .filter(Boolean).join("\n"),
  }));
  const skipped = number(report.skipped_blocked);
  return {
    title: "Trả lời khách tiềm năng của ONE",
    summary: text(report.summary),
    items,
    sources: [],
    notes: skipped ? [`Bỏ qua ${skipped} khách vì địa chỉ đã từ chối nhận tin trong Sổ đồng ý.`] : [],
    badge: "BẢN NHÁP · CHƯA GỬI · chủ duyệt mới gửi",
  };
}

function sales(report) {
  if (report?.mode === "one_leads") return leadReplies(report);
  const items = list(report.drafts).map((d) => {
    const owed = number(d?.overdue_receivable_minor);
    const quote = d?.quote && typeof d.quote === "object" ? formatVnd(d.quote.total_minor) : "không có";
    return {
      label: `${text(d?.customer_name) || "(không tên)"} · ${SALES_KINDS[d?.kind] || text(d?.kind)} · mua gần nhất ${text(d?.last_order_date)} · chu kỳ ${text(d?.cycle_days)} ngày`,
      detail: [d?.subject ? `Tiêu đề: ${text(d.subject)}` : "", text(d?.message), `Báo giá: ${quote}`,
        owed ? `Lưu ý: khách đang nợ quá hạn ${formatVnd(owed)}` : "", d?.next_step ? `Bước tiếp: ${text(d.next_step)}` : ""]
        .filter(Boolean).join("\n"),
    };
  });
  const total = number(report.candidates_total);
  return {
    title: `Khách cần chăm sóc ngày ${text(report.as_of)}`,
    summary: text(report.summary),
    items,
    sources: [],
    notes: [...list(report.notes).map(text), ...(report.truncated ? [`Chỉ hiện ${items.length}/${total ?? "?"} khách; tăng số khách tối đa nếu cần.`] : [])],
    badge: "BẢN NHÁP · CHƯA GỬI · chủ duyệt rồi tự gửi",
  };
}

const FORMAT_LABELS = { blog: "Bài website (SEO)", social: "Bài mạng xã hội" };

// ONE-047: Search Console figures computed by code (not by the model) that the drafts were based on.
export function searchNotes(search) {
  if (!search || typeof search !== "object") return [];
  const period = `${text(search.from)} → ${text(search.to)}`;
  const row = (i) => `"${text(i?.query)}" (hiển thị ${Number(i?.impressions) || 0}, nhấp ${Number(i?.clicks) || 0}, vị trí ${Number(i?.position) || 0})`;
  const notes = [];
  if (list(search.opportunities).length) notes.push(`Từ khóa cơ hội Search Console ${period} (vị trí 5–20, ít nhấp): ${list(search.opportunities).slice(0, 10).map(row).join("; ")}`);
  if (list(search.top_queries).length) notes.push(`Từ khóa mang nhiều lượt nhấp nhất: ${list(search.top_queries).slice(0, 10).map(row).join("; ")}`);
  return notes.length ? notes : [`Search Console ${period}: chưa có từ khóa cơ hội.`];
}

function marketing(report) {
  const items = list(report.drafts).map((d) => ({
    label: `${FORMAT_LABELS[d?.format] || text(d?.format)} · ${text(d?.title)}`,
    detail: [d?.meta_description ? `Mô tả SEO: ${text(d.meta_description)}` : "",
      list(d?.keywords).length ? `Từ khóa: ${list(d.keywords).map(text).join(", ")}` : "",
      list(d?.outline).length ? `Dàn ý: ${list(d.outline).map(text).join(" / ")}` : "",
      text(d?.body), d?.call_to_action ? `Kêu gọi: ${text(d.call_to_action)}` : "",
      list(d?.hashtags).length ? list(d.hashtags).map(text).join(" ") : "",
      d?.image_idea ? `Gợi ý ảnh: ${text(d.image_idea)}` : ""].filter(Boolean).join("\n"),
  }));
  return {
    title: `Bản nháp nội dung${report.business_name ? ` · ${text(report.business_name)}` : ""}`,
    summary: text(report.summary),
    items,
    sources: [],
    notes: [...list(report.notes).map(text),
      ...(list(report.products_used).length ? [`Sản phẩm bán chạy đã dùng: ${list(report.products_used).map(text).join(", ")}`] : []),
      ...searchNotes(report.search_terms)],
    badge: "BẢN NHÁP · CHƯA ĐĂNG · chủ sửa rồi tự đăng",
  };
}

const OPS_KINDS = { out_of_stock: "HẾT HÀNG", low_stock: "SẮP HẾT", slow_moving: "CHẬM BÁN" };

function qty(value) {
  const n = number(value);
  return n === null ? "?" : new Intl.NumberFormat("vi-VN").format(n);
}

function operations(report) {
  const days = number(report.params?.sales_days);
  const items = list(report.items).map((i) => {
    const cover = number(i?.days_of_cover);
    const since = number(i?.days_since_last_sale);
    return {
      label: `[${OPS_KINDS[i?.kind] || text(i?.kind)}] ${text(i?.label) || "(không tên)"}`,
      detail: [`Tồn: ${qty(i?.on_hand)} (${qty(i?.warehouses)} kho) · bán ${qty(i?.units_sold)} trong ${days ?? "?"} ngày`
        + (cover !== null ? ` · đủ bán khoảng ${qty(cover)} ngày` : ""),
        number(i?.suggested_quantity) !== null ? `Gợi ý nhập thêm: ${qty(i.suggested_quantity)}` : "",
        i?.kind === "slow_moving" ? (since !== null ? `Lần bán gần nhất: ${text(i?.last_sale_date)} (${qty(since)} ngày trước)` : "Chưa bán trong kỳ xem xét") : "",
        number(i?.stock_value_at_cost_minor) !== null ? `Giá trị tồn theo giá vốn: ${formatVnd(i.stock_value_at_cost_minor)}` : "",
        text(i?.comment)].filter(Boolean).join("\n"),
    };
  });
  const totals = report.totals && typeof report.totals === "object" ? report.totals : {};
  const unmatched = number(report.unmatched_inventory_rows);
  return {
    title: `Cảnh báo kho ngày ${text(report.as_of)}`,
    summary: text(report.summary),
    items,
    sources: [],
    notes: [...list(report.notes).map(text),
      `Tổng: hết hàng ${qty(totals.out_of_stock ?? 0)}, sắp hết ${qty(totals.low_stock ?? 0)}, chậm bán ${qty(totals.slow_moving ?? 0)}`,
      ...(report.truncated ? [`Chỉ hiện ${items.length} mục; tăng số mục tối đa nếu cần.`] : []),
      ...(unmatched ? [`${qty(unmatched)} dòng tồn kho chưa khớp mã sản phẩm, chưa được xét.`] : [])],
    badge: "NỘI BỘ · không tự đặt hàng",
  };
}

// ONE-041: figures are computed by the system; amounts in minor units ending in _minor.
function value(metric, v) {
  return typeof metric === "string" && metric.endsWith("_minor") ? formatVnd(v) : qty(v);
}

const LEVELS = { high: "cao", medium: "vừa", low: "thấp" };

function strategy(report) {
  const items = list(report.goals).map((g) => {
    const pct = number(g?.change_percent);
    return {
      label: `${text(g?.title)} · ${text(g?.metric)}`,
      detail: [`Mức hiện tại (trung bình mỗi tháng): ${value(g?.metric, g?.baseline)} → mục tiêu: ${value(g?.metric, g?.target)}`
        + (pct === null ? "" : ` (${pct > 0 ? "+" : ""}${pct}%)`),
        text(g?.rationale), ...list(g?.actions).map((a) => `- ${text(a)}`)].filter(Boolean).join("\n"),
    };
  });
  return {
    title: `Mục tiêu ${report.horizon === "quarter" ? "quý" : "tháng"} ${text(report.target_period?.from)} → ${text(report.target_period?.to)}`,
    summary: text(report.summary),
    items,
    sources: [],
    notes: [...list(report.observations).map((o) => `${text(o?.metric)} = ${value(o?.metric, o?.value)}: ${text(o?.comment)}`),
      ...list(report.risks).map((r) => `Rủi ro: ${text(r)}`),
      `Dựa trên ${qty(report.window?.months)} tháng: ${text(report.window?.from)} → ${text(report.window?.to)}`],
    badge: "ĐỀ XUẤT · chủ quyết định mục tiêu",
  };
}

const IDEA_KINDS = { improve: "Cải tiến", bundle: "Combo", new_offer: "Sản phẩm/dịch vụ mới", retire: "Ngừng/thay thế",
  pricing_review: "Xem lại giá", packaging: "Cách đóng gói/bán" };

function product(report) {
  const items = list(report.ideas).map((i) => ({
    label: `[${IDEA_KINDS[i?.kind] || text(i?.kind)}] ${text(i?.title)} · ưu tiên ${LEVELS[i?.priority] || text(i?.priority)} · công sức ${LEVELS[i?.effort] || text(i?.effort)}`,
    detail: [list(i?.about).length ? `Liên quan: ${list(i.about).map(text).join(", ")}` : "", `Vấn đề: ${text(i?.problem)}`,
      `Đề xuất: ${text(i?.proposal)}`].filter(Boolean).join("\n"),
  }));
  const products = list(report.products).slice(0, 10).map((p) =>
    `${text(p?.label)}: ${formatVnd(p?.revenue_minor)} (kỳ trước ${formatVnd(p?.previous_revenue_minor)})`);
  return {
    title: `Đề xuất sản phẩm ngày ${text(report.as_of)}`,
    summary: text(report.summary),
    items,
    sources: [],
    notes: [...list(report.notes).map(text), ...products],
    badge: "ĐỀ XUẤT · không tự đổi giá hay sản phẩm",
  };
}

const AREAS = { data_sources: "Nguồn dữ liệu", agents: "Agent", schedules: "Lịch chạy", models: "Model AI", budget: "Ngân sách",
  security: "Bảo mật", reliability: "Độ ổn định", other: "Khác" };

function engineering(report) {
  const items = list(report.proposals).map((p) => {
    const values = p?.values && typeof p.values === "object" ? Object.entries(p.values).slice(0, 5) : [];
    return {
      label: `[${AREAS[p?.area] || text(p?.area)}] ${text(p?.title)} · ưu tiên ${LEVELS[p?.priority] || text(p?.priority)}`,
      detail: [`Vấn đề: ${text(p?.problem)}`, `Đề xuất: ${text(p?.proposal)}`, p?.verify ? `Kiểm chứng: ${text(p.verify)}` : "",
        values.length ? `Số liệu: ${values.map(([k, v]) => `${text(k)} = ${value(k, v)}`).join(", ")}` : ""].filter(Boolean).join("\n"),
    };
  });
  return {
    title: `Đề xuất kỹ thuật ${text(report.window?.from).slice(0, 10)} → ${text(report.window?.to).slice(0, 10)}`,
    summary: text(report.summary),
    items,
    sources: [],
    notes: list(report.notes).map(text),
    badge: "ĐỀ XUẤT · không sửa code, không deploy, không tạo ticket",
  };
}

const CARE_CATEGORIES = { price: "Hỏi giá", order: "Đặt hàng", technical: "Kỹ thuật", complaint: "Khiếu nại", warranty: "Bảo hành", other: "Khác" };
const CARE_PRIORITIES = { high: "cao", normal: "thường", low: "thấp" };

// ONE-054: reply drafts for the owner; template answers were appended by code.
function customerCare(report) {
  const m = report.metrics && typeof report.metrics === "object" ? report.metrics : {};
  const items = list(report.drafts).map((d) => ({
    label: `[${CARE_CATEGORIES[d?.category] || text(d?.category)}] ${text(d?.ref)} · ưu tiên ${CARE_PRIORITIES[d?.priority] || text(d?.priority)}${d?.needs_owner ? " · CẦN CHỦ XEM" : ""}`,
    detail: [text(d?.reply), list(d?.templates).length ? `Mẫu đã dùng: ${list(d.templates).map(text).join(", ")}` : "",
      d?.reason ? `Ghi chú: ${text(d.reason)}` : ""].filter(Boolean).join("\n"),
  }));
  // ONE-055: replies to Google reviews; the owner checks and posts them on Google (ONE posts nothing).
  for (const d of list(report.review_drafts)) {
    const stars = Number.isInteger(d?.rating) && d.rating >= 1 && d.rating <= 5 ? `${d.rating} sao` : "? sao";
    items.push({
      label: `[Đánh giá Google ${stars}] ${text(d?.ref)}${d?.needs_owner ? " · CẦN CHỦ XEM" : ""}`,
      detail: [text(d?.reply), list(d?.templates).length ? `Mẫu đã dùng: ${list(d.templates).map(text).join(", ")}` : "",
        d?.reason ? `Ghi chú: ${text(d.reason)}` : "", "Chủ kiểm tra rồi dán trả lời trên Google Business Profile."]
        .filter(Boolean).join("\n"),
    });
  }
  // ONE-066: Messenger replies go out only after an owner approves them, inside the 24-hour window.
  for (const d of list(report.chat_drafts)) {
    items.push({
      label: `[Messenger · ${CARE_CATEGORIES[d?.category] || text(d?.category)}] ${text(d?.ref)} · ưu tiên ${CARE_PRIORITIES[d?.priority] || text(d?.priority)}${d?.needs_owner ? " · CẦN CHỦ XEM" : ""}`,
      detail: [text(d?.reply), list(d?.templates).length ? `Mẫu đã dùng: ${list(d.templates).map(text).join(", ")}` : "",
        d?.reason ? `Ghi chú: ${text(d.reason)}` : "", "Tạo yêu cầu gửi Messenger bên dưới; chủ duyệt mới gửi, chỉ trong 24 giờ từ tin cuối của khách."]
        .filter(Boolean).join("\n"),
    });
  }
  const r = m.reviews && typeof m.reviews === "object" ? m.reviews : null;
  const ms = m.messenger && typeof m.messenger === "object" ? m.messenger : null;
  return {
    title: `Trả lời khách (bản nháp) ${text(report.as_of).slice(0, 10)}`,
    summary: text(report.summary),
    items,
    sources: [],
    notes: [...list(report.notes).map(text),
      `Đang chờ: ${qty(m.open ?? 0)} (quá hạn ${qty(m.overdue ?? 0)}), khiếu nại mở ${qty(m.open_complaints ?? 0)}`,
      ...(r ? [`Đánh giá Google ${qty(r.days ?? 90)} ngày: ${qty(r.total ?? 0)} đánh giá, chưa trả lời ${qty(r.unanswered ?? 0)} (từ 3 sao trở xuống ${qty(r.unanswered_low ?? 0)})`] : []),
      ...(ms ? [`Messenger đang chờ: ${qty(ms.waiting ?? 0)} (còn trong 24 giờ ${qty(ms.window_open ?? 0)}, quá 24 giờ ${qty(ms.window_closed ?? 0)}: trả lời trực tiếp trong Meta Business Suite)`] : [])],
    badge: "BẢN NHÁP · không tự gửi cho khách",
  };
}

const KINDS = { work_check: workCheck, research, ceo_plan: ceoPlan, finance, audit, sales, marketing, operations, strategy, product, engineering,
  customer_care: customerCare };
const LABELS = { work_check: "Kiểm việc", research: "Nghiên cứu", ceo_plan: "CEO", finance: "Tài chính", audit: "Kiểm soát", sales: "Bán hàng",
  marketing: "Marketing", operations: "Kho", strategy: "Chiến lược", product: "Sản phẩm", engineering: "Kỹ thuật",
  customer_care: "Chăm sóc khách" }; // ONE-138: same Vietnamese names as ROLE_LABELS

export function reportView(row) {
  const report = row?.report && typeof row.report === "object" && !Array.isArray(row.report) ? row.report : {};
  const build = KINDS[row?.kind];
  const body = build ? build(report) : { title: "Loại báo cáo chưa hỗ trợ", summary: "", items: [], sources: [], notes: [], badge: "" };
  return { id: text(row?.id), kind: LABELS[row?.kind] || text(row?.kind), createdAt: text(row?.created_at), cost: formatVnd(row?.actual_minor), ...body };
}

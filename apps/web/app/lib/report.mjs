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

function sales(report) {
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

const KINDS = { research, ceo_plan: ceoPlan, finance, audit, sales };
const LABELS = { research: "Research", ceo_plan: "CEO", finance: "Finance", audit: "Auditor", sales: "Sales / CSKH" };

export function reportView(row) {
  const report = row?.report && typeof row.report === "object" && !Array.isArray(row.report) ? row.report : {};
  const build = KINDS[row?.kind];
  const body = build ? build(report) : { title: "Loại báo cáo chưa hỗ trợ", summary: "", items: [], sources: [], notes: [], badge: "" };
  return { id: text(row?.id), kind: LABELS[row?.kind] || text(row?.kind), createdAt: text(row?.created_at), cost: formatVnd(row?.actual_minor), ...body };
}

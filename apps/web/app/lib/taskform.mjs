// ONE-076: "Giao việc" in two steps. Step 1 picks an agent; step 2 shows only that agent's fields.
// Field names and limits are the ones taskInput() in forms.mjs reads (the API is still the authority);
// templates only pre-fill the form, nothing is sent until the owner presses the button.
import { CEO_MODES, MARKETING_FORMATS, STRATEGY_HORIZONS, vnToday } from "./forms.mjs";

const dayShift = (iso, days) => new Date(Date.parse(`${iso}T00:00:00Z`) + days * 86400000).toISOString().slice(0, 10);

// Last full Monday–Sunday week and last calendar month, in Vietnam dates.
export function ranges(today = vnToday()) {
  const weekday = (new Date(`${today}T00:00:00Z`).getUTCDay() + 6) % 7; // Monday = 0
  const lastSunday = dayShift(today, -weekday - 1);
  const firstOfMonth = `${today.slice(0, 8)}01`;
  const lastMonthEnd = dayShift(firstOfMonth, -1);
  return {
    week: { from: dayShift(lastSunday, -6), to: lastSunday },
    month: { from: `${lastMonthEnd.slice(0, 8)}01`, to: lastMonthEnd },
    last7: { from: dayShift(today, -6), to: today },
  };
}

const num = (name, label, min, max, placeholder, hint) => ({ name, label, type: "number", min, max, placeholder, hint });
const txt = (name, label, max, placeholder, hint, wide = true) => ({ name, label, type: "text", max, placeholder, hint, wide });
const date = (name, label, hint, required = false) => ({ name, label, type: "date", hint, required });
const NOTE = txt("note", "Ghi chú cho agent", 500, "Ví dụ: xưng em, gọi anh/chị; nhấn mạnh giao trong ngày");

export function agentSpecs(today = vnToday()) {
  const r = ranges(today);
  return {
    sales: {
      name: "Sales", desc: "Soạn tin nhắc khách sắp hết mực và báo giá. Chủ duyệt rồi mới gửi.", cost: "dưới 1.000 đ",
      fields: [date("as_of", "Tính đến ngày", "Để trống là hôm nay"), num("lead_days", "Báo trước mấy ngày", 0, 60, "7"),
        num("default_cycle_days", "Chu kỳ cho khách mới mua 1 lần (ngày)", 7, 730, "", "Để trống là mặc định"), num("max_customers", "Tối đa bao nhiêu khách", 1, 15, "10"),
        txt("offer", "Ưu đãi chèn nguyên văn vào tin", 200, "Ví dụ: Miễn phí giao hàng nội thành"), NOTE],
      templates: [
        { label: "Nhắc khách sắp hết mực tuần này", values: { lead_days: "7", max_customers: "10" } },
        { label: "Báo giá kèm ưu đãi cho khách cũ", values: { lead_days: "14", offer: "Giảm 10% khi nạp từ 3 hộp" } },
      ],
    },
    customer_care: {
      name: "Chăm sóc khách", desc: "Soạn trả lời tin khách, đánh giá Google, tin Messenger.", cost: "khoảng 1.000 đ",
      fields: [num("max_tickets", "Số tin khách tối đa", 1, 30, "15"), num("max_reviews", "Số đánh giá Google tối đa", 0, 30, "10"),
        num("max_chats", "Số hội thoại Messenger tối đa", 0, 30, "15"), NOTE],
      templates: [
        { label: "Trả lời đánh giá Google mới", values: { max_tickets: "5", max_reviews: "10", max_chats: "0" } },
        { label: "Trả lời tin Messenger tồn", values: { max_tickets: "5", max_reviews: "0", max_chats: "15" } },
      ],
    },
    marketing: {
      name: "Marketing", desc: "Soạn bài website (SEO) và bài mạng xã hội.", cost: "khoảng 1.500 đ",
      fields: [txt("topic", "Chủ đề", 300, "Ví dụ: Sửa máy in tại nhà quận 10"), { name: "formats", label: "Loại bài", type: "formats", options: MARKETING_FORMATS },
        num("max_drafts", "Số bài tối đa", 1, 5, "2", "Không ít hơn số loại bài đã chọn"),
        txt("keywords", "Từ khóa SEO", 700, "Cách nhau dấu phẩy, tối đa 10"),
        { name: "use_top_products", label: "Dựa vào sản phẩm bán chạy", type: "select", options: { yes: "Có", no: "Không" }, hint: "Chỉ khi người giao là admin/chủ" }, NOTE],
      templates: [
        { label: "Bài SEO dịch vụ nạp mực", values: { topic: "Nạp mực máy in tận nơi tại TP.HCM", keywords: "nạp mực, nạp mực máy in, nạp mực tận nơi", formats: ["blog"], max_drafts: "1" } },
        { label: "2 bài Facebook tuần này", values: { topic: "Ưu đãi cuối năm cho văn phòng", formats: ["social"], max_drafts: "2" } },
      ],
    },
    operations: {
      name: "Operations (kho)", desc: "Cảnh báo hàng sắp hết, gợi ý nhập, hàng chậm bán.", cost: "dưới 1.000 đ",
      fields: [date("as_of", "Tính đến ngày", "Để trống là hôm nay"), num("sales_days", "Xét số bán trong (ngày)", 7, 365, "30"),
        num("cover_days", "Báo sắp hết khi còn đủ bán dưới (ngày)", 1, 180, "14"), num("target_days", "Gợi ý nhập đủ bán (ngày)", 1, 365, "30", "Không nhỏ hơn ô trên"),
        num("slow_days", "Chậm bán khi không bán trong (ngày)", 14, 730, "90"), num("max_items", "Tối đa bao nhiêu mục", 1, 30, "20"), NOTE],
      templates: [
        { label: "Kiểm kho hằng tuần", values: {} },
        { label: "Tìm hàng tồn lâu", values: { slow_days: "60", max_items: "30" } },
      ],
    },
    finance: {
      name: "Finance", desc: "Báo cáo doanh thu, lãi gộp, công nợ, chi phí theo khoảng ngày.", cost: "dưới 1.000 đ",
      fields: [date("from", "Từ ngày", "", true), date("to", "Đến ngày", "", true), txt("question", "Câu hỏi thêm", 500, "Ví dụ: dịch vụ nào lãi nhất?", "Không bắt buộc")],
      defaults: r.last7,
      templates: [
        { label: "Tổng kết tuần trước", values: r.week },
        { label: "Tổng kết tháng trước", values: r.month },
        { label: "Công nợ cần thu", values: { ...r.month, question: "Khách nào nợ quá 30 ngày, tổng bao nhiêu, nên gọi ai trước?" } },
      ],
    },
    auditor: {
      name: "Auditor", desc: "Soát chi tiêu và số liệu, tìm điểm bất thường.", cost: "dưới 1.000 đ",
      fields: [date("from", "Từ ngày", "", true), date("to", "Đến ngày", "", true)],
      defaults: r.last7,
      templates: [{ label: "Soát tuần trước", values: r.week }, { label: "Soát tháng trước", values: r.month }],
    },
    ceo: {
      name: "CEO", desc: "Chia một mục tiêu thành việc cho các phòng (việc con cần chủ duyệt), hoặc tóm tắt bản tin trong ngày.", cost: "khoảng 2.000 đ",
      fields: [{ name: "brief", label: "Việc của CEO", type: "select", options: CEO_MODES },
        txt("goal", "Mục tiêu (khi chia việc)", 500, "Ví dụ: Thu hết công nợ quá 30 ngày trong tháng này")],
      templates: [
        { label: "Tóm tắt bản tin sáng", values: { brief: "morning" } },
        { label: "Tăng khách mua lại mực", values: { goal: "Tăng 20% khách mua lại mực trong tháng tới" } },
        { label: "Thu công nợ quá hạn", values: { goal: "Thu hết công nợ quá 30 ngày trong tháng này" } },
      ],
    },
    strategy: {
      name: "Strategy", desc: "Đề xuất mục tiêu tháng hoặc quý dựa trên số liệu.", cost: "khoảng 1.000 đ",
      fields: [date("as_of", "Tính đến ngày", "Để trống là hôm nay"), { name: "horizon", label: "Mục tiêu cho", type: "select", options: STRATEGY_HORIZONS },
        num("lookback_months", "Dựa trên số tháng gần nhất", 1, 12, "3"), num("max_goals", "Tối đa mục tiêu", 1, 5, "3"), txt("focus", "Trọng tâm", 500, "Ví dụ: dịch vụ mực định kỳ")],
      templates: [{ label: "Mục tiêu tháng tới", values: { horizon: "month" } }, { label: "Mục tiêu quý", values: { horizon: "quarter", lookback_months: "6" } }],
    },
    product: {
      name: "Product", desc: "Đề xuất cải tiến sản phẩm và dịch vụ.", cost: "khoảng 1.000 đ",
      fields: [date("as_of", "Tính đến ngày", "Để trống là hôm nay"), num("review_days", "Xem lại số ngày", 30, 365, "90"), num("max_ideas", "Tối đa đề xuất", 1, 10, "5"), txt("focus", "Trọng tâm", 500, "")],
      templates: [{ label: "Ý tưởng gói mực định kỳ", values: { focus: "Gói mực định kỳ cho văn phòng nhỏ" } }],
    },
    engineering: {
      name: "Engineering", desc: "Đề xuất cải tiến kỹ thuật. Không sửa code, không deploy.", cost: "khoảng 1.000 đ",
      fields: [num("review_days", "Xem lại số ngày", 7, 365, "30"), num("max_ideas", "Tối đa đề xuất", 1, 10, "5"), txt("focus", "Trọng tâm", 500, "")],
      templates: [{ label: "Rà lỗi đồng bộ dữ liệu", values: { focus: "Lỗi đồng bộ nguồn dữ liệu và lượt agent chạy lỗi" } }],
    },
    research: {
      name: "Research", desc: "Tìm hiểu và trả lời một câu hỏi, có nguồn.", cost: "khoảng 1.000 đ",
      fields: [txt("question", "Câu hỏi", 500, "Ví dụ: Máy in nào bán chạy cho văn phòng nhỏ năm nay?")],
      templates: [{ label: "Giá dịch vụ của đối thủ", values: { question: "Giá nạp mực máy in Brother ở TP.HCM hiện nay khoảng bao nhiêu?" } }],
    },
  };
}

// Order of agent cards: the ones the owner uses most first.
export const AGENT_ORDER = ["sales", "customer_care", "marketing", "operations", "finance", "auditor", "ceo", "strategy", "product", "engineering", "research"];

// Form values for step 2: the chosen template (by index) over the agent's defaults; "" when unset.
export function formValues(spec, tpl) {
  const t = Number.isInteger(tpl) && tpl >= 0 && tpl < (spec?.templates?.length || 0) ? spec.templates[tpl] : null;
  return { title: t?.label || "", values: { ...(spec?.defaults || {}), ...(t?.values || {}) } };
}

// "?tpl=1" → 1; anything else → null.
export function tplParam(value) {
  return typeof value === "string" && /^\d{1,2}$/.test(value) ? Number(value) : null;
}

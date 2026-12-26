// ONE-228: what the Hỏi ONE page shows for one answer. Runs in the browser: no server imports here.
import { vnDateTime } from "./datetime.mjs";

export const EXAMPLES = ["Tháng này ai nợ nhiều nhất", "Doanh thu tuần này", "Hôm nay đã thu bao nhiêu tiền", "Cần nhập hàng gì",
  "Hàng nào tồn lâu không bán", "Khách nào lâu không mua lại", "Báo giá sửa nào khách chưa trả lời", "Việc nào quá hạn"];
const HREF = /^\/[a-z][a-z/-]{0,40}$/;
const str = (v) => (typeof v === "string" ? v : "");
const list = (v) => (Array.isArray(v) ? v : []);

export function errorText(status) {
  if (status === 401) return "Phiên đăng nhập đã hết. Đăng nhập lại rồi hỏi tiếp.";
  if (status === 403) return "Chỉ admin và chủ hỏi được.";
  if (status === 422) return "Câu hỏi dài từ 1 đến 200 ký tự.";
  return "ONE chưa trả lời được lúc này. Thử lại sau ít phút.";
}

export function answerView(body) {
  if (!body || typeof body !== "object") return null;
  const suggestions = list(body.suggestions).filter((s) => typeof s === "string").slice(0, 7);
  if (body.understood !== true) return { understood: false, suggestions };
  const at = vnDateTime(body.as_of);
  return {
    understood: true, suggestions,
    title: [str(body.title), str(body.period)].filter(Boolean).join(", "),
    lines: list(body.lines).map(str).filter(Boolean),
    rows: list(body.rows).map((r) => ({ name: str(r?.name), value: str(r?.value) })).filter((r) => r.name),
    more: Number.isInteger(body.more) && body.more > 0 ? body.more : 0,
    href: HREF.test(str(body.href)) ? body.href : null,
    note: str(body.note),
    source: at ? `Số lấy lúc ${at}` : "",
    stale: body.stale === true,
  };
}

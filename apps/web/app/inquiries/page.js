import { isUuid } from "../lib/api.mjs";
import { SOURCES, STAGES } from "../lib/inquiries.mjs";
import { InquiryForm, StageForms } from "../lib/inquiryviews.js";
import { Nav, Notice } from "../lib/messages.js";
import { text } from "../lib/report.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

function vn(value) {
  if (!value) return "";
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? "" : d.toLocaleString("vi-VN", { timeZone: "Asia/Ho_Chi_Minh", dateStyle: "short", timeStyle: "short" });
}

function n(value) {
  return Number.isFinite(Number(value)) ? Number(value) : 0;
}

// ONE-098: every person who asks, the channel they came from and how fast they were answered (admin+). The
// answering case ("Trả lời khách hỏi", 5 minutes in working hours) goes to Sales staff. Nothing here sends anything.
export default async function Inquiries({ searchParams }) {
  const { ok, error } = await searchParams;
  const me = await load("/me");
  const data = await load("/org/inquiries");
  const body = data.status === 200 && data.body && typeof data.body === "object" ? data.body : null;
  const summary = body?.summary || {};
  const sources = Array.isArray(summary.sources) ? summary.sources.filter((s) => Object.hasOwn(SOURCES, s?.source)) : [];
  const total = summary.total || {};
  const rows = Array.isArray(body?.inquiries) ? body.inquiries.filter((i) => isUuid(i?.id)).slice(0, 500) : [];
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} />
      <h1>Khách hỏi</h1>
      <Notice ok={ok} error={error} />
      {data.status === 403 ? <p role="alert">Chỉ admin/owner xem được danh sách. Nhân viên ghi khách hỏi ở trang Việc của tôi.</p> : null}
      {data.status !== 200 && data.status !== 403 ? <p role="alert">Không tải được (mã {data.status}).</p> : null}
      {body ? (
        <>
          <p>Mỗi người hỏi (gọi, Zalo, Facebook, đến cửa hàng...) ghi vào đây kèm nguồn. Hệ thống mở ngay Việc <strong>trả lời trong 5 phút</strong> (giờ làm việc thứ 2–thứ 7, 7:30–18:00) cho nhân viên bán hàng; quá hạn thì nhắc, 10 phút sau báo CEO, rồi chờ chủ.</p>
          <InquiryForm back="/inquiries" />
          <h2>{n(summary.days) || 30} ngày qua theo nguồn</h2>
          {sources.length === 0 ? <p className="empty">Chưa có khách hỏi.</p> : (
            <table>
              <thead><tr><th>Nguồn</th><th>Khách hỏi</th><th>Đã trả lời</th><th>Trả lời đúng 5 phút</th><th>Thời gian trả lời (trung vị)</th><th>Chốt đơn</th><th>Không mua</th></tr></thead>
              <tbody>
                {sources.map((s) => (
                  <tr key={s.source}>
                    <td>{SOURCES[s.source]}</td><td>{n(s.received)}</td><td>{n(s.replied)}</td>
                    <td>{n(s.on_time)}{Number.isInteger(s.on_time_percent) ? ` (${s.on_time_percent}%)` : ""}</td>
                    <td>{s.median_reply_minutes === null || s.median_reply_minutes === undefined ? "—" : `${n(s.median_reply_minutes)} phút`}</td>
                    <td>{n(s.won)}</td><td>{n(s.lost)}</td>
                  </tr>
                ))}
                <tr><td><strong>Tổng</strong></td><td>{n(total.received)}</td><td>{n(total.replied)}</td><td>{n(total.on_time)}{Number.isInteger(total.on_time_percent) ? ` (${total.on_time_percent}%)` : ""}</td><td></td><td>{n(total.won)}</td><td>{n(total.lost)}</td></tr>
              </tbody>
            </table>
          )}
          <p><small>Cột Chốt đơn ở đây do nhân viên đánh dấu. Đối chiếu với đơn đầu tiên trong phần mềm bán hàng (theo SĐT/MST) sẽ có ở bước sau.</small></p>
          <h2>Danh sách</h2>
          {rows.length === 0 ? null : (
            <table>
              <thead><tr><th>Nhận lúc</th><th>Khách</th><th>Nguồn · cần gì</th><th>Trạng thái</th><th>Người phụ trách</th><th></th></tr></thead>
              <tbody>
                {rows.map((i) => (
                  <tr key={i.id}>
                    <td>{vn(i.received_at)}{i.stage === "new" ? <><br /><small>Hạn trả lời {vn(i.reply_due_at)}</small></> : null}</td>
                    <td>{text(i.name)}<br /><small>{text(i.phone)}{i.tax_code ? ` · MST ${text(i.tax_code)}` : ""}</small></td>
                    <td>{SOURCES[i.source] || text(i.source)}{i.source_detail ? ` (${text(i.source_detail)})` : ""}<br /><small>{text(i.need)}</small></td>
                    <td>{STAGES[i.stage] || text(i.stage)}{i.first_reply_at ? <><br /><small>Trả lời lúc {vn(i.first_reply_at)}</small></> : null}{i.lost_reason ? <><br /><small>{text(i.lost_reason)}</small></> : null}</td>
                    <td>{text(i.assignee_label) || "—"}</td>
                    <td><StageForms id={i.id} stage={i.stage} back="/inquiries" /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          <p><small>Số điện thoại và MST chỉ admin/owner và người được giao Việc thấy, không gửi cho AI, không ghi vào nhật ký.</small></p>
        </>
      ) : null}
    </main>
  );
}

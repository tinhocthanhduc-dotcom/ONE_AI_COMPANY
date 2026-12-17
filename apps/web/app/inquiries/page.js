import { isUuid } from "../lib/api.mjs";
import { SOURCES, STAGES, fromMessenger, quoteLink, quoteSummary } from "../lib/inquiries.mjs";
import { ContactForm, InquiryForm, StageForms } from "../lib/inquiryviews.js";
import { Nav, Notice } from "../lib/messages.js";
import { LoadError, PageHead } from "../lib/PageParts.js";
import { text } from "../lib/report.mjs";
import { money } from "../lib/quote.mjs";
import { load } from "../lib/session.js";
import { vnDateTime } from "../lib/datetime.mjs";

export const dynamic = "force-dynamic";


function n(value) {
  return Number.isFinite(Number(value)) ? Number(value) : 0;
}

// ONE-098: every person who asks, the channel they came from and how fast they were answered (admin+). The
// answering case ("Trả lời khách hỏi", 5 minutes in working hours) goes to Sales staff. Nothing here sends anything.
export default async function Inquiries({ searchParams }) {
  const { ok, error } = await searchParams;
  const me = await load("/me");
  const data = await load("/org/inquiries");
  // ONE-099: new customers of this month from the sales software (first order matched by phone/tax code).
  const fresh = data.status === 200 ? await load("/org/inquiries/new-customers") : null;
  const nc = fresh?.status === 200 && fresh.body && typeof fresh.body === "object" ? fresh.body : null;
  const body = data.status === 200 && data.body && typeof data.body === "object" ? data.body : null;
  const summary = body?.summary || {};
  const sources = Array.isArray(summary.sources) ? summary.sources.filter((s) => Object.hasOwn(SOURCES, s?.source)) : [];
  const total = summary.total || {};
  const rows = Array.isArray(body?.inquiries) ? body.inquiries.filter((i) => isUuid(i?.id)).slice(0, 500) : [];
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <PageHead title="Khách hỏi" intro="Người hỏi theo nguồn, tốc độ trả lời và kết quả; khách cần giá thì sang bước Báo giá." />
      <Notice ok={ok} error={error} />
      <LoadError status={data.status} forbidden="Chỉ admin/owner xem được danh sách. Nhân viên ghi khách hỏi ở trang Việc của tôi." />
      {body ? (
        <>
          <div className="quick-actions">
            <InquiryForm back="/inquiries" />
            <details className="quick help">
              <summary className="btn btn-quiet">Cách hoạt động</summary>
              <p>Mỗi người hỏi (gọi, Zalo, Facebook, đến cửa hàng...) ghi vào đây kèm nguồn; người lần đầu nhắn Fanpage qua Messenger được ghi tự động (chưa có SĐT thì nhân viên điền thêm). Hệ thống mở ngay Việc <strong>trả lời trong 5 phút</strong> (giờ làm việc thứ 2–thứ 7, 7:30–18:00) cho nhân viên bán hàng; quá hạn thì nhắc, 10 phút sau báo CEO, rồi chờ chủ.</p>
            </details>
          </div>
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
          <p><small>Chốt đơn: nhân viên đánh dấu, hoặc hệ thống tự ghi khi thấy đơn đầu tiên của khách trong phần mềm bán hàng.</small></p>
          {nc ? (
            <>
              <h2>Khách mới tháng {text(nc.month)}</h2>
              {nc.matching ? null : <p className="note-warn">Chưa ghép được khách hỏi với đơn hàng: máy chủ chưa bật ghép theo SĐT/MST. Nhờ người cài đặt máy chủ bật (khóa ONE_CONTACT_HASH_KEY, mục cài đặt).</p>}
              <p>Khách mới có đơn đầu tháng này: <strong>{n(nc.all_new_customers)}</strong> (mọi khách trong phần mềm bán hàng) · qua khách hỏi: <strong>{n(nc.via_inquiries)}</strong>, đơn đầu {money(nc.via_inquiries_minor)} · khách cũ quay lại qua khách hỏi: {n(nc.returning_via_inquiries)}{nc.repeat_inquiries ? ` · hỏi lại (không tính thêm): ${n(nc.repeat_inquiries)}` : ""}</p>
              {Array.isArray(nc.by_source) && nc.by_source.length ? (
                <table>
                  <thead><tr><th>Nguồn</th><th>Khách mới có đơn</th><th>Tổng đơn đầu</th></tr></thead>
                  <tbody>{nc.by_source.filter((r) => Object.hasOwn(SOURCES, r?.source)).map((r) => <tr key={r.source}><td>{SOURCES[r.source]}</td><td>{n(r.customers)}</td><td>{money(r.first_orders_minor)}</td></tr>)}</tbody>
                </table>
              ) : null}
              <p><small>Ghép theo SĐT hoặc MST: ONE chỉ giữ mã băm của số khách trong phần mềm bán hàng, không giữ số. Đơn đầu là đơn không hủy sớm nhất kể từ 1 ngày trước lúc ghi khách hỏi; khách đã mua trước đó tính là khách cũ quay lại.</small></p>
            </>
          ) : null}
          <h2>Danh sách</h2>
          {rows.length === 0 ? null : (
            <table>
              <thead><tr><th>Nhận lúc</th><th>Khách</th><th>Nguồn · cần gì</th><th>Trạng thái</th><th>Người phụ trách</th><th></th></tr></thead>
              <tbody>
                {rows.map((i) => (
                  <tr key={i.id} id={typeof i.ref === "string" && /^ONE-[0-9A-F]{8}$/.test(i.ref) ? `kh-${i.ref}` : undefined}>
                    <td>{vnDateTime(i.received_at)}{i.stage === "new" ? <><br /><small>Hạn trả lời {vnDateTime(i.reply_due_at)}</small></> : null}</td>
                    <td>{text(i.name)}{i.ref ? <> · <code>{text(i.ref)}</code></> : null}<br /><small>{text(i.phone)}{i.tax_code ? ` · MST ${text(i.tax_code)}` : ""}{fromMessenger(i) ? <>{i.phone || i.tax_code ? " · " : ""}<a href="/support">trả lời trên Messenger</a></> : null}</small></td>
                    <td>{SOURCES[i.source] || text(i.source)}{i.source_detail ? ` (${text(i.source_detail)})` : ""}{i.campaign_code ? ` · mã ${text(i.campaign_code)}` : ""}<br /><small>{text(i.need)}</small></td>
                    <td>{STAGES[i.stage] || text(i.stage)}{i.matched_at ? <><br /><small>Đơn đầu {vnDateTime(i.first_order_at)}: {money(i.first_order_minor)}{i.counted_new ? " (khách mới)" : i.customer_was_new ? " (khách mới, đã tính ở lần hỏi trước)" : " (khách cũ)"}{i.customer_name ? ` · ${text(i.customer_name)}` : ""}</small></> : null}{i.first_reply_at ? <><br /><small>Trả lời lúc {vnDateTime(i.first_reply_at)}</small></> : null}{quoteSummary(i.quote) ? <><br /><small>Báo giá: {text(quoteSummary(i.quote))}</small></> : null}{i.lost_reason ? <><br /><small>{text(i.lost_reason)}</small></> : null}</td>
                    <td>{text(i.assignee_label) || "—"}</td>
                    <td>{quoteLink(i.quote_link) ? <p><a className="btn" href={quoteLink(i.quote_link)} target="_blank" rel="noopener noreferrer">Tạo báo giá</a></p> : null}<StageForms id={i.id} stage={i.stage} back="/inquiries" />{i.matched_at ? null : <ContactForm id={i.id} missing={!i.phone && !i.tax_code} back="/inquiries" />}</td>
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

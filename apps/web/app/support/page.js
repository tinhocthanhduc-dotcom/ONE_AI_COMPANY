import Link from "next/link";
import { isUuid } from "../lib/api.mjs";
import { Nav, Notice } from "../lib/messages.js";
import { LoadError, PageHead, Panel } from "../lib/PageParts.js";
import { text } from "../lib/report.mjs";
import { load } from "../lib/session.js";
import { CATEGORIES, CHANNELS, PRIORITIES, minutes, replyNote } from "../lib/support.mjs";
import { vnDateTime } from "../lib/datetime.mjs";

export const dynamic = "force-dynamic";


// ONE-054 (ADR-0006 D7): customer messages staff record from any channel, and answers the owner approved in advance.
export default async function Support({ searchParams }) {
  const { ok, error } = await searchParams;
  const me = await load("/me");
  const data = await load("/org/support");
  const owner = me.body?.role === "owner";
  const body = data.status === 200 && data.body && typeof data.body === "object" ? data.body : {};
  const m = body.metrics || {};
  const tickets = Array.isArray(body.tickets) ? body.tickets.filter((t) => isUuid(t?.id)) : [];
  const templates = Array.isArray(body.templates) ? body.templates.filter((t) => isUuid(t?.id)) : [];
  const rm = body.review_metrics && typeof body.review_metrics === "object" ? body.review_metrics : null;
  const reviews = Array.isArray(body.reviews) ? body.reviews.filter((r) => isUuid(r?.id)) : [];
  const mm = body.messenger_metrics && typeof body.messenger_metrics === "object" ? body.messenger_metrics : null;
  const chats = Array.isArray(body.chats) ? body.chats.filter((c) => isUuid(c?.id)) : [];
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <PageHead title="Chăm sóc khách hàng" intro="Tin khách từ mọi kênh, Messenger và đánh giá Google đang chờ trả lời. Agent Customer Care soạn nháp (tên khách không bao giờ gửi cho model); không có gì tự gửi cho khách.">
        {data.status === 200 ? <a href="#ghi-tin" className="btn">Ghi tin khách</a> : null}
      </PageHead>
      <Notice ok={ok} error={error} />
      <LoadError status={data.status} forbidden="Chỉ admin/owner xem được trang này (có tin nhắn của khách)." />
      {data.status === 200 ? (
        <>
          <div className="facts">
            <div className="fact"><span className="fact-label">Đang chờ trả lời</span><span className="fact-value">{Number(m.open) || 0}</span><span className="fact-note">Quá hạn {Number(m.overdue) || 0}</span></div>
            <div className="fact"><span className="fact-label">Khiếu nại đang mở</span><span className={Number(m.overdue_complaints) ? "fact-value warn" : "fact-value"}>{Number(m.open_complaints) || 0}</span><span className="fact-note">Quá hạn {Number(m.overdue_complaints) || 0}</span></div>
            <div className="fact"><span className="fact-label">{Number(m.days) || 30} ngày qua</span><span className="fact-value">{Number(m.received_recent) || 0}</span><span className="fact-note">Tin nhận · đã trả lời {Number(m.answered_recent) || 0}</span></div>
            <div className="fact"><span className="fact-label">Trả lời lần đầu (trung vị)</span><span className="fact-value">{minutes(m.median_first_response_minutes)}</span></div>
          </div>
          <Panel title="Tin khách">
          {tickets.length === 0 ? <p className="empty">Chưa có tin nào. Ghi tin khách ở khung bên dưới.</p> : (
            <table>
              <thead><tr><th>Nhận lúc</th><th>Kênh</th><th>Khách</th><th>Nội dung</th><th>Loại · ưu tiên</th><th>Trạng thái</th><th></th></tr></thead>
              <tbody>
                {tickets.map((t) => (
                  <tr key={t.id}>
                    <td>{vnDateTime(t.received_at)}</td>
                    <td>{CHANNELS[t.channel] || text(t.channel)}</td>
                    <td>{text(t.customer_label)}</td>
                    <td style={{ whiteSpace: "pre-wrap", maxWidth: "30em" }}>{text(t.message)}{t.reply ? <><br /><small>Đã trả lời: {text(t.reply)}</small></> : null}</td>
                    <td>{CATEGORIES[t.category] || "chưa phân loại"} · {PRIORITIES[t.priority] || "—"}{t.due_at ? <><br /><small>hạn {vnDateTime(t.due_at)}</small></> : null}</td>
                    <td>{t.status === "open" ? (t.overdue ? <strong>Quá hạn</strong> : "Chờ trả lời") : t.status === "answered" ? "Đã trả lời" : "Đã đóng"}</td>
                    <td>
                      {t.status === "open" ? (
                        <form method="post" action="/actions/support">
                          <input type="hidden" name="op" value="answer" />
                          <input type="hidden" name="ticket_id" value={t.id} />
                          <textarea name="reply" maxLength={2000} rows={2} cols={30} placeholder="Nội dung đã trả lời (không bắt buộc)" aria-label="Nội dung đã trả lời" />
                          <br /><button type="submit">Đã trả lời</button>
                        </form>
                      ) : null}
                      {t.status !== "closed" ? (
                        <form method="post" action="/actions/support">
                          <input type="hidden" name="op" value="close" />
                          <input type="hidden" name="ticket_id" value={t.id} />
                          <button type="submit">Đóng</button>
                        </form>
                      ) : null}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          </Panel>
          <Panel title="Ghi tin khách" id="ghi-tin">
          <form method="post" action="/actions/support">
            <input type="hidden" name="op" value="ticket" />
            <p><label>Kênh <select name="channel" required>{Object.entries(CHANNELS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>{" "}
              <label>Tên/nick khách (không bắt buộc) <input name="customer_label" maxLength={100} /></label>{" "}
              <label>Loại <select name="category" defaultValue=""><option value="">(để agent phân loại)</option>{Object.entries(CATEGORIES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>{" "}
              <label>Nhận lúc (giờ VN, trống = bây giờ) <input type="datetime-local" name="received_at" /></label></p>
            <p><label>Nội dung tin<br /><textarea name="message" required maxLength={2000} rows={4} cols={70} /></label></p>
            <p><small>Email và số điện thoại trong tin được che trước khi lưu.</small></p>
            <button type="submit">Ghi tin</button>
          </form>
          </Panel>
          <Panel title="Messenger đang chờ trả lời">
          {mm ? <p>Đang chờ: <strong>{Number(mm.waiting) || 0}</strong> · còn trong {Number(mm.window_hours) || 24} giờ: {Number(mm.window_open) || 0} · quá {Number(mm.window_hours) || 24} giờ: {Number(mm.window_closed) || 0} (Meta không cho Page trả lời tự động nữa, trả lời trực tiếp trong Meta Business Suite)</p> : null}
          {chats.length === 0 ? <p className="empty">Không có hội thoại nào đang chờ (hoặc chưa kết nối nguồn Facebook Messenger ở trang Nguồn dữ liệu).</p> : (
            <table>
              <thead><tr><th>Tin cuối của khách</th><th>Hạn trả lời</th><th>Nội dung (đã che liên hệ)</th></tr></thead>
              <tbody>
                {chats.map((c) => (
                  <tr key={c.id}><td>{vnDateTime(c.last_customer_at)}</td><td>{c.window_open ? vnDateTime(c.window_closes_at) : <strong>Đã quá 24 giờ</strong>}</td><td style={{ whiteSpace: "pre-wrap", maxWidth: "30em" }}>{text(c.message) || "(không có chữ, có thể là ảnh)"}</td></tr>
                ))}
              </tbody>
            </table>
          )}
          <p><small>Agent Customer Care soạn nháp trả lời (nội dung tin chỉ gửi cho model khi policy cho phép trường support_message; tên và mã khách không bao giờ gửi). Từ báo cáo, admin tạo yêu cầu gửi; chủ duyệt mới gửi qua Messenger của Page.</small></p>
          </Panel>
          <Panel title="Đánh giá Google chưa trả lời">
          {rm ? <p>{Number(rm.days) || 90} ngày qua: {Number(rm.total) || 0} đánh giá, trung bình {rm.average_rating == null ? "—" : `${Number(rm.average_rating).toLocaleString("vi-VN")} sao`} · chưa trả lời {Number(rm.unanswered) || 0} (từ 3 sao trở xuống {Number(rm.unanswered_low) || 0}){Number(rm.replies_rejected) ? ` · ${Number(rm.replies_rejected)} trả lời bị Google từ chối` : ""}</p> : null}
          {reviews.length === 0 ? <p className="empty">Không có đánh giá nào đang chờ (hoặc app Marketing chưa gửi đánh giá về ONE).</p> : (
            <table>
              <thead><tr><th>Ngày</th><th>Sao</th><th>Nội dung (đã che liên hệ)</th><th>Trả lời</th></tr></thead>
              <tbody>
                {reviews.map((r) => {
                  const live = r.reply && (r.reply.status === "queued" || r.reply.status === "claimed");
                  const note = replyNote(r.reply);
                  return (
                    <tr key={r.id}><td>{vnDateTime(r.reviewed_at)}</td><td>{Number.isInteger(r.rating) ? r.rating : "?"}</td><td style={{ whiteSpace: "pre-wrap", maxWidth: "26em" }}>{text(r.comment) || "(không có nội dung)"}</td>
                      <td>
                        {note ? <p><small>{note}</small></p> : null}
                        {r.origin !== "app" ? (r.draft ? <small>Nháp: {text(r.draft)}</small> : <small>Dán trả lời trên Google.</small>) : live ? (owner ? (
                          <form method="post" action="/actions/support">
                            <input type="hidden" name="op" value="review_reply_cancel" />
                            <input type="hidden" name="review_id" value={r.id} />
                            <button type="submit">Lấy lại</button>
                          </form>
                        ) : null) : owner ? (
                          <form method="post" action="/actions/support">
                            <input type="hidden" name="op" value="review_reply" />
                            <input type="hidden" name="review_id" value={r.id} />
                            <textarea name="body" required maxLength={4000} rows={3} cols={36} defaultValue={typeof r.draft === "string" ? r.draft : ""} placeholder="Câu trả lời công khai trên Google" aria-label="Câu trả lời công khai trên Google" />
                            <br /><button type="submit">Duyệt và đăng lên Google</button>
                          </form>
                        ) : (r.draft ? <small>Nháp chờ chủ duyệt: {text(r.draft)}</small> : <small>Chờ chủ duyệt.</small>)}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
          <p><small>Agent Customer Care soạn nháp trả lời các đánh giá này (chỉ gửi số sao cho model; nội dung đánh giá chỉ khi policy cho phép trường review_comment). Đánh giá do app Marketing đọc từ Google: chủ sửa nháp, bấm “Duyệt và đăng lên Google”, app đăng đúng chữ đó. Mỗi câu chủ duyệt riêng, không có gì tự đăng.</small></p>
          </Panel>
          <Panel title="Câu trả lời mẫu (chủ duyệt)">
          <p><small>Agent chỉ được trích nguyên văn các câu trả lời này cho giờ mở cửa, địa chỉ, chính sách, giá… Không sửa được: muốn đổi thì ngừng mẫu cũ và tạo mẫu mới.</small></p>
          <ul>
            {templates.map((q) => (
              <li key={q.id}><strong>{text(q.topic)}</strong>: {text(q.question)}<br />→ {text(q.answer)} {q.status === "retired" ? <em>(đã ngừng)</em> : owner ? (
                <form method="post" action="/actions/support" style={{ display: "inline" }}>
                  <input type="hidden" name="op" value="retire" />
                  <input type="hidden" name="template_id" value={q.id} />
                  <button type="submit">Ngừng dùng</button>
                </form>
              ) : null}</li>
            ))}
          </ul>
          {owner ? (
            <form method="post" action="/actions/support">
              <input type="hidden" name="op" value="template" />
              <p><label>Chủ đề <input name="topic" required maxLength={80} placeholder="Giờ mở cửa" /></label>{" "}
                <label>Câu hỏi <input name="question" required maxLength={300} size={50} /></label></p>
              <p><label>Câu trả lời đã duyệt<br /><textarea name="answer" required maxLength={1500} rows={3} cols={70} /></label></p>
              <button type="submit">Duyệt câu trả lời mẫu</button>
            </form>
          ) : <p>Chỉ chủ (owner) thêm hoặc ngừng câu trả lời mẫu.</p>}
          </Panel>
          <p><small>Báo cáo của agent Customer Care nằm ở <Link href="/tasks">trang task</Link>; trả lời qua email thì tạo yêu cầu gửi từ báo cáo, chủ duyệt mới gửi.</small></p>
        </>
      ) : null}
    </main>
  );
}

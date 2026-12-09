import Link from "next/link";
import { isUuid } from "../lib/api.mjs";
import { Nav, Notice } from "../lib/messages.js";
import { ROLE_LABELS, WEB_DECIDABLE } from "../lib/forms.mjs";
import { text } from "../lib/report.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

const ACTIONS = { "ceo.subtask": "CEO đề xuất task con", "outbound.email": "Gửi email ra ngoài", "outbound.wordpress": "Đăng/gỡ bài WordPress", "outbound.facebook_page": "Đăng/xóa bài Facebook Page" };

// ONE-046: publish time as Vietnam time for the owner.
function vnTime(iso) {
  const d = typeof iso === "string" ? new Date(iso) : null;
  if (!d || Number.isNaN(d.getTime())) return null;
  return `${new Date(d.getTime() + 7 * 3600 * 1000).toISOString().slice(0, 16).replace("T", " ")} (giờ VN)`;
}
const SOURCES = { sales: "Sales / CSKH", marketing: "Marketing" };

export default async function Approvals({ searchParams }) {
  const { ok, error } = await searchParams;
  const me = await load("/me");
  const pending = await load("/org/approvals?status=pending&limit=100");
  const rows = pending.status === 200 && Array.isArray(pending.body) ? pending.body.filter((r) => isUuid(r?.id)) : [];
  const admin = ["admin", "owner"].includes(me.body?.role);
  const owner = me.body?.role === "owner";
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} />
      <h1>Chờ duyệt</h1>
      <Notice ok={ok} error={error} />
      {pending.status !== 200 ? <p role="alert">Không tải được danh sách (mã {pending.status}).</p> : null}
      {rows.length === 0 && pending.status === 200 ? <p>Không có việc chờ duyệt.</p> : null}
      {rows.map((r) => {
        const p = r.action_payload && typeof r.action_payload === "object" ? r.action_payload : {};
        return (
          <article key={r.id}>
            <h2>{ACTIONS[r.action_type] || text(r.action_type)}</h2>
            {r.action_type === "ceo.subtask" ? (
              <ul>
                <li>Tiêu đề: {text(p.title)}</li>
                <li>Giao cho: {ROLE_LABELS[p.role_key] || text(p.role_key)}</li>
                <li>Mô tả: {text(p.brief)}</li>
                <li>Ưu tiên: {text(p.priority)}</li>
              </ul>
            ) : r.action_type === "outbound.email" ? (
              p.hidden ? <p>Nội dung thư chỉ admin/owner xem được.</p> : (
                <>
                  <ul>
                    <li>Gửi tới: <strong>{text(p.to)}</strong></li>
                    <li>Tiêu đề: {text(p.subject) || "(trống, hệ thống dùng tiêu đề mặc định)"}</li>
                    {p.source && typeof p.source === "object" ? <li>Từ bản nháp: {SOURCES[p.source.kind] || text(p.source.kind)} #{Number(p.source.draft_index) + 1}</li> : null}
                  </ul>
                  <pre style={{ whiteSpace: "pre-wrap", border: "1px solid #ccc", padding: "0.5em" }}>{text(p.body)}</pre>
                  <p><small>Duyệt = cho phép gửi thật đúng nội dung trên, một lần (khi kênh email đang bật). Muốn sửa thì từ chối rồi chuẩn bị lại từ báo cáo. Nếu báo xung đột: đã đủ hạn mức thư/ngày, thư giống hệt đã gửi trong 24 giờ, hoặc nội dung không hợp lệ.</small></p>
                </>
              )
            ) : r.action_type === "outbound.wordpress" ? (
              p.hidden ? <p>Nội dung bài chỉ admin/owner xem được.</p> : p.op === "withdraw" ? (
                <p>Gỡ bài WordPress #{Number(p.post_id)} về <strong>nháp</strong> (không xóa). Duyệt = worker chuyển bài này về nháp trên site.</p>
              ) : (
                <>
                  <ul>
                    <li>Tiêu đề: <strong>{text(p.title)}</strong></li>
                    <li>Đăng lúc: {p.publish_at ? vnTime(p.publish_at) || text(p.publish_at) : "ngay khi duyệt"}</li>
                    <li>Đường dẫn: {text(p.slug)}</li>
                    {p.source && typeof p.source === "object" ? <li>Từ bản nháp: {SOURCES[p.source.kind] || text(p.source.kind)} #{Number(p.source.draft_index) + 1}</li> : null}
                  </ul>
                  <pre style={{ whiteSpace: "pre-wrap", border: "1px solid #ccc", padding: "0.5em" }}>{text(p.body)}</pre>
                  <p><small>Duyệt = cho phép đăng đúng bài trên lên WordPress của cửa hàng (hẹn giờ thì WordPress tự đăng đúng giờ). Đổi ý sau khi đã đẩy lên: vào trang Gửi đi bấm Gỡ bài. Nếu báo xung đột: chưa kết nối WordPress, giờ đăng còn dưới 10 phút, đủ hạn mức bài/ngày hoặc bài giống hệt đã đăng trong 24 giờ.</small></p>
                </>
              )
            ) : r.action_type === "outbound.facebook_page" ? (
              p.hidden ? <p>Nội dung bài chỉ admin/owner xem được.</p> : p.op === "withdraw" ? (
                <p><strong>Xóa</strong> bài Facebook {text(p.post_id)} khỏi Page (Facebook không có nháp, không khôi phục được). Duyệt = worker xóa bài này.</p>
              ) : (
                <>
                  <ul>
                    <li>Đăng lúc: {p.publish_at ? vnTime(p.publish_at) || text(p.publish_at) : "ngay khi duyệt"}</li>
                    {p.source && typeof p.source === "object" ? <li>Từ bản nháp: {SOURCES[p.source.kind] || text(p.source.kind)} #{Number(p.source.draft_index) + 1}</li> : null}
                  </ul>
                  <pre style={{ whiteSpace: "pre-wrap", border: "1px solid #ccc", padding: "0.5em" }}>{text(p.message)}</pre>
                  <p><small>Duyệt = cho phép đăng đúng nội dung trên lên Facebook Page của cửa hàng (hẹn giờ thì Facebook tự đăng đúng giờ, thấy ở mục Bài đã lên lịch). Nếu báo xung đột: chưa kết nối Facebook, giờ đăng còn dưới 20 phút, đủ hạn mức bài/ngày hoặc bài giống hệt đã đăng trong 24 giờ.</small></p>
                </>
              )
            ) : <p>{text(JSON.stringify(p)).slice(0, 2000)}</p>}
            <p><small>Hết hạn: {text(r.expires_at)} · {isUuid(r.task_id) ? <Link href={`/tasks/${r.task_id}`}>task gốc</Link> : null}</small></p>
            {!WEB_DECIDABLE.includes(r.action_type) ? <p>Loại này chỉ xem trên web; duyệt bằng quy trình riêng sau khi xem đủ nội dung.</p> : r.action_type.startsWith("outbound.") && !owner ? <p>Chỉ chủ (owner) duyệt được việc gửi ra ngoài.</p> : admin ? ["approved", "rejected"].map((d) => (
              <form key={d} method="post" action="/actions/approval-decide" style={{ display: "inline", marginRight: "1em" }}>
                <input type="hidden" name="approval_id" value={r.id} />
                <input type="hidden" name="decision" value={d} />
                <button type="submit">{d === "approved" ? "Duyệt" : "Từ chối"}</button>
              </form>
            )) : <p>Chỉ admin/owner duyệt được.</p>}
          </article>
        );
      })}
    </main>
  );
}

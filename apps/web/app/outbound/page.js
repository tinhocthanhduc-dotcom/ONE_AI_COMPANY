import Link from "next/link";
import { isUuid } from "../lib/api.mjs";
import { Nav, Notice } from "../lib/messages.js";
import { PageHead } from "../lib/PageParts.js";
import { OUTBOUND_ERRORS, OUTBOUND_STATUS, bulkSummary } from "../lib/outbound.mjs";
import { text } from "../lib/report.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

// ONE-042: what was sent outside, and the owner's reconciliation of sends of unknown outcome.
export default async function Outbound({ searchParams }) {
  const { ok, error } = await searchParams;
  const me = await load("/me");
  const list = await load("/org/outbound?limit=100");
  const rows = list.status === 200 && Array.isArray(list.body) ? list.body.filter((r) => isUuid(r?.id)) : [];
  const owner = me.body?.role === "owner";
  const admin = ["admin", "owner"].includes(me.body?.role);
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <PageHead title="Thư và bài chờ gửi" intro="Thư, bài, tin nhắn đã được chủ duyệt và trạng thái gửi." />
      <Notice ok={ok} error={error} />
      <p><small>Chỉ thư/bài đã được chủ duyệt mới vào đây. Bài WordPress chưa rõ kết quả: chủ mở trang Bài viết trên WordPress kiểm rồi xác nhận. Kênh email thật mặc định tắt; khi tắt, thư nằm ở trạng thái chờ gửi. Hệ thống không bao giờ tự gửi lại một thư chưa rõ kết quả.</small></p>
      {list.status === 403 ? <p role="alert">Chỉ admin/owner xem được trang này.</p> : null}
      {list.status !== 200 && list.status !== 403 ? <p role="alert">Không tải được danh sách (mã {list.status}).</p> : null}
      {rows.length === 0 && list.status === 200 ? <p>Chưa có thư nào được duyệt gửi.</p> : null}
      {rows.length ? (
        <table>
          <thead><tr><th>Lúc duyệt</th><th>Kênh</th><th>Người nhận</th><th>Tiêu đề</th><th>Trạng thái</th><th>Ghi chú</th><th></th></tr></thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id}>
                <td>{text(r.decided_at || r.created_at)}</td>
                <td>{text(r.channel)}</td>
                <td>{text(r.recipient)}</td>
                <td>{text(r.subject)}{r.channel === "wordpress" && /^\d{1,15}$/.test(r.provider_message_id || "") ? ` · bài #${r.provider_message_id}` : ""}{r.channel === "facebook_page" && /^\d{5,25}_\d{1,25}$/.test(r.provider_message_id || "") ? ` · bài ${r.provider_message_id}` : ""}{r.channel === "brevo" && bulkSummary(r.provider_message_id) ? ` · ${bulkSummary(r.provider_message_id)}` : ""}{r.publish_at ? ` · hẹn ${text(r.publish_at)}` : ""}</td>
                <td>{OUTBOUND_STATUS[r.status] || text(r.status)}{r.attempts ? ` · ${Number(r.attempts)} lần thử` : ""}</td>
                <td>{r.last_error_code ? OUTBOUND_ERRORS[r.last_error_code] || text(r.last_error_code) : ""}{isUuid(r.task_id) ? <> · <Link href={`/tasks/${r.task_id}`}>task</Link></> : null}</td>
                <td>
                  {(r.channel === "wordpress" || r.channel === "facebook_page") && r.op === "publish" && r.status === "sent" && admin ? (
                    <form method="post" action="/actions/outbound-withdraw" style={{ display: "inline", marginRight: "0.5em" }}>
                      <input type="hidden" name="action_id" value={r.id} />
                      <button type="submit">{r.channel === "wordpress" ? "Gỡ bài (về nháp)" : "Xóa bài trên Facebook (chờ duyệt)"}</button>
                    </form>
                  ) : null}
                  {r.status === "needs_reconciliation" && owner ? ["sent", "failed"].map((result) => (
                    <form key={result} method="post" action="/actions/outbound-reconcile" style={{ display: "inline", marginRight: "0.5em" }}>
                      <input type="hidden" name="action_id" value={r.id} />
                      <input type="hidden" name="result" value={result} />
                      <button type="submit">{result === "sent" ? (r.channel === "wordpress" ? "Đã thấy bài trên WordPress" : r.channel === "facebook_page" ? "Đã thấy bài trên Facebook" : "Đã thấy trong hộp thư Đã gửi") : "Không thấy, ghi không gửi được"}</button>
                    </form>
                  )) : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
    </main>
  );
}

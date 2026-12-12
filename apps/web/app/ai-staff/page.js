import Link from "next/link";
import { isUuid } from "../lib/api.mjs";
import { DEPARTMENTS, MAX_BODY } from "../lib/aistaff.mjs";
import { CopyButton } from "../lib/CopyButton.js";
import { Nav, Notice } from "../lib/messages.js";
import { LoadError, PageHead, Panel } from "../lib/PageParts.js";
import { text } from "../lib/report.mjs";
import { load } from "../lib/session.js";
import { vnDateTime } from "../lib/datetime.mjs";

export const dynamic = "force-dynamic";

function n(value) {
  return Number(value) || 0;
}

// ONE-139: departments the owner hands to AI, and the messages AI prepared for him to send (phone/Zalo).
// ONE sends nothing: "Đã gửi" records that the owner sent it, and the case moves to its next step.
export default async function AiStaff({ searchParams }) {
  const { ok, error } = await searchParams;
  const me = await load("/me");
  const data = await load("/org/agent-staff");
  const body = data.status === 200 && data.body && typeof data.body === "object" ? data.body : null;
  const departments = Array.isArray(body?.departments) ? body.departments.filter((d) => DEPARTMENTS.includes(d?.department)) : [];
  const calls = Array.isArray(body?.calls) ? body.calls.filter((c) => isUuid(c?.case_id)) : [];
  const drafts = Array.isArray(body?.drafts) ? body.drafts.filter((d) => isUuid(d?.id) && isUuid(d?.case_id)) : [];
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} />
      <PageHead title="AI làm thay" intro="Phòng nào chưa có nhân viên, anh/chị bật AI làm thay. AI soạn sẵn tin nhắc nợ, mời mua lại, nhắc báo giá; anh/chị sao chép, gửi qua Zalo hoặc điện thoại rồi bấm Đã gửi. Việc cần người thật (gọi, giao hàng, quyết định) tự về Việc của tôi." />
      <Notice ok={ok} error={error} />
      <LoadError status={data.status} forbidden="Chỉ chủ doanh nghiệp xem được trang này." />
      {body ? (
        <>
          <Panel title={`Anh gọi hôm nay (${calls.length})`}>
            <p><small>Mỗi ngày tối đa {n(body.calls_per_day) || 5} cuộc gọi mới được giao cho anh/chị, khoản tiền lớn nhất trước (hôm nay đã giao {n(body.calls_today)}). Cuộc gọi còn lại chờ ngày sau; riêng nhắc nợ thì AI soạn thêm một tin thay cuộc gọi.</small></p>
            {calls.length === 0 ? <p className="empty">Hôm nay chưa có cuộc gọi nào.</p> : (
              <ul className="draft-list">
                {calls.map((c) => (
                  <li key={c.case_id} className="draft-item">
                    <strong><Link href={`/cases/${c.case_id}`}>{text(c.case_title)}</Link></strong>
                    <p><small>{text(c.step_title)}{c.overdue ? " · quá hạn" : ""}{c.step_due_at ? ` · hạn ${vnDateTime(c.step_due_at)}` : ""}</small></p>
                  </li>
                ))}
              </ul>
            )}
            <p><small>Gọi xong, ghi kết quả ở Việc (lời hứa trả, khách không mua...) như trước.</small></p>
          </Panel>
          <Panel title={`Tin AI soạn chờ gửi (${drafts.length})`}>
            {drafts.length === 0 ? <p className="empty">Chưa có tin nào chờ gửi. Bật AI làm thay cho một phòng ở bên dưới; tin mới xuất hiện ở đây sau vài phút.</p> : (
              <form method="post" action="/actions/ai-staff" className="ai-drafts">
                <input type="hidden" name="op" value="decide" />
                <p><small>Chọn các tin đã gửi (tối đa 50 một lần). ONE không tự gửi tin nào.</small></p>
                <ul className="draft-list">
                  {drafts.map((d) => (
                    <li key={d.id} className="draft-item">
                      <label className="draft-pick">
                        <input type="checkbox" name="id" value={d.id} />{" "}
                        <strong>{text(d.case_title)}</strong>
                      </label>
                      <p><small>{text(d.department_name)} · {text(d.step_title)}{d.overdue ? " · quá hạn" : ""}{d.step_due_at ? ` · hạn ${vnDateTime(d.step_due_at)}` : ""} · <Link href={`/cases/${d.case_id}`}>Xem Việc</Link></small></p>
                      <textarea id={`body-${d.id}`} form={`edit-${d.id}`} name="body" className="draft-body" rows={4} maxLength={MAX_BODY} defaultValue={typeof d.body === "string" ? d.body : ""} aria-label="Nội dung tin" />
                      <p><small>{d.edited ? "Anh/chị đã sửa tin này. " : ""}Sao chép lấy đúng chữ đang có trong ô. Sửa chữ thì nên bấm Lưu bản sửa để ONE ghi đúng tin đã gửi.</small></p>
                      <div className="my-act">
                        <CopyButton value={typeof d.body === "string" ? d.body : ""} sourceId={`body-${d.id}`} />
                        <button type="submit" form={`edit-${d.id}`} className="btn btn-quiet">Lưu bản sửa</button>
                        <button type="submit" form={`redraft-${d.id}`} className="btn btn-quiet">Soạn lại</button>
                      </div>
                    </li>
                  ))}
                </ul>
                <div className="my-act">
                  <button type="submit" name="decision" value="sent" className="btn">Đã gửi các tin đã chọn</button>
                  <button type="submit" name="decision" value="skip" className="btn btn-quiet">Tôi tự làm các Việc đã chọn</button>
                </div>
              </form>
            )}
            {drafts.map((d) => (
              <span key={d.id} hidden>
                <form id={`edit-${d.id}`} method="post" action="/actions/ai-staff">
                  <input type="hidden" name="op" value="edit" />
                  <input type="hidden" name="draft" value={d.id} />
                </form>
                <form id={`redraft-${d.id}`} method="post" action="/actions/ai-staff">
                  <input type="hidden" name="op" value="redraft" />
                  <input type="hidden" name="draft" value={d.id} />
                </form>
              </span>
            ))}
            {drafts.length > 0 ? <p><small>Soạn lại: AI viết lại theo số nợ, ngày mới nhất (ví dụ khách vừa trả một phần); bản anh/chị sửa sẽ bị thay.</small></p> : null}
          </Panel>
          <Panel title="Phòng giao cho AI">
            <table>
              <thead><tr><th>Phòng</th><th>Việc AI đang giữ</th><th>Việc chưa ai nhận</th><th></th></tr></thead>
              <tbody>
                {departments.map((d) => (
                  <tr key={d.department}>
                    <td>{text(d.name)}{d.has_agent ? null : <><br /><small>Chưa có agent phòng này: chỉ giao việc cần người cho anh/chị.</small></>}</td>
                    <td>{n(d.agent_cases)}</td>
                    <td>{n(d.unassigned)}</td>
                    <td>
                      <form method="post" action="/actions/ai-staff">
                        <input type="hidden" name="op" value="department" />
                        <input type="hidden" name="department" value={d.department} />
                        <input type="hidden" name="enabled" value={d.enabled ? "0" : "1"} />
                        <button type="submit" className={d.enabled ? "btn btn-quiet" : "btn"}>{d.enabled ? "Tắt AI làm thay" : "Bật AI làm thay"}</button>
                      </form>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p><small>Bật: Việc chưa ai nhận của phòng sẽ được giao ngay. Bước nhắn tin có mẫu thì AI soạn tin; bước gọi điện, giao hàng hay quyết định thì giao anh/chị. Tắt: Việc đã giao giữ nguyên, có thể giao lại ở trang Việc.</small></p>
          </Panel>
        </>
      ) : null}
    </main>
  );
}

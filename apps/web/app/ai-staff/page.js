import Link from "next/link";
import { isUuid } from "../lib/api.mjs";
import { AUTO, DEPARTMENTS, MAX_BODY } from "../lib/aistaff.mjs";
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

// ONE-149: A+ rules (GOVERNANCE v0.5): status and why a rule stopped.
const RULE_STATUS = { pending: "Chờ anh/chị duyệt", active: "Đang chạy", rejected: "Đã từ chối", paused: "Đã dừng", expired: "Hết hạn" };
const STOP_REASON = { owner: "anh/chị bấm dừng", stop_all: "Dừng tất cả tự quyền", limit: "chạm hạn mức tin/ngày",
  template_changed: "mẫu tin đã đổi", expired: "hết hạn", rejected: "bị từ chối" };
const money = (v) => `${n(v).toLocaleString("vi-VN")} đ`;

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
  const auto = body ? await load("/org/autonomy") : null;
  const ab = auto?.status === 200 && auto.body && typeof auto.body === "object" ? auto.body : null;
  const rules = Array.isArray(ab?.rules) ? ab.rules.filter((r) => isUuid(r?.id)) : [];
  const done = Array.isArray(ab?.today) ? ab.today.filter((t) => isUuid(t?.id) && isUuid(t?.case_id)) : [];
  const running = rules.some((r) => r.status === "active");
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
          {ab ? (
            <Panel title="Tự quyền (A+): AI tự làm theo quy tắc anh/chị duyệt">
              <p><small>Bản này là <strong>chạy thử</strong>: ONE chỉ ghi lại tin nào quy tắc sẽ tự gửi, anh/chị vẫn tự gửi như trên. Khi có Zalo OA + ZNS, quy tắc mới mới được gửi thật. Chỉ nhắc nợ khách đã mua hàng, khoản đến {money(AUTO.maxAmount)}, {AUTO.firstHour}h–{AUTO.lastHour}h, tối đa {AUTO.maxDays} ngày mỗi lần duyệt.</small></p>
              {rules.length === 0 ? <p className="empty">Chưa có quy tắc nào.</p> : (
                <table>
                  <thead><tr><th>Quy tắc</th><th>Giới hạn</th><th>Trạng thái</th><th>Hôm nay</th><th></th></tr></thead>
                  <tbody>
                    {rules.map((r) => (
                      <tr key={r.id}>
                        <td>{text(r.title)}<br /><small>{r.channel === "dry_run" ? "Chạy thử" : text(r.channel)}</small></td>
                        <td><small>{n(r.daily_limit)} tin/ngày · nợ đến {money(r.max_amount_minor)} · {n(r.send_from_hour)}h–{n(r.send_to_hour)}h</small></td>
                        <td>{RULE_STATUS[r.status] || text(r.status)}{r.status === "pending" ? <><br /><small><Link href="/approvals">Mở Chờ duyệt</Link></small></> : null}{r.status === "active" && vnDateTime(r.valid_until) ? <><br /><small>đến {vnDateTime(r.valid_until)}</small></> : null}{r.stopped_reason && r.status !== "active" ? <><br /><small>{STOP_REASON[r.stopped_reason] || text(r.stopped_reason)}</small></> : null}</td>
                        <td>{n(r.today)}</td>
                        <td>{r.status === "active" ? (
                          <form method="post" action="/actions/ai-staff">
                            <input type="hidden" name="op" value="pause" />
                            <input type="hidden" name="rule" value={r.id} />
                            <button type="submit" className="btn btn-quiet">Dừng</button>
                          </form>
                        ) : null}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
              {running ? (
                <form method="post" action="/actions/ai-staff">
                  <input type="hidden" name="op" value="stop_all" />
                  <button type="submit" className="btn-danger">Dừng tất cả tự quyền</button>
                </form>
              ) : null}
              <details className="help">
                <summary>Tạo quy tắc nhắc nợ mới</summary>
                <form method="post" action="/actions/ai-staff" className="auto-rule">
                  <input type="hidden" name="op" value="rule" />
                  <input type="hidden" name="kind" value="collect_remind" />
                  <label>Tối đa tin/ngày <input type="number" name="daily_limit" min={1} max={AUTO.maxDaily} defaultValue={10} required /></label>
                  <label>Khoản nợ tối đa (đ) <input type="number" name="max_amount_minor" min={1000} max={AUTO.maxAmount} step={1000} defaultValue={AUTO.maxAmount} required /></label>
                  <label>Từ giờ <input type="number" name="send_from_hour" min={AUTO.firstHour} max={AUTO.lastHour - 1} defaultValue={AUTO.firstHour} required /></label>
                  <label>Đến giờ <input type="number" name="send_to_hour" min={AUTO.firstHour + 1} max={AUTO.lastHour} defaultValue={AUTO.lastHour} required /></label>
                  <label>Hiệu lực (ngày) <input type="number" name="valid_days" min={1} max={AUTO.maxDays} defaultValue={AUTO.maxDays} required /></label>
                  <button type="submit" className="btn">Gửi quy tắc sang Chờ duyệt</button>
                </form>
                <p><small>Agent phòng Tài chính đề xuất quy tắc; anh/chị duyệt ở Chờ duyệt thì mới chạy. Chạm hạn mức ngày, đổi mẫu tin hoặc hết hạn thì quy tắc tự dừng.</small></p>
              </details>
            </Panel>
          ) : null}
          {ab ? (
            <Panel title={`Đã tự làm hôm nay (${done.length})`}>
              {done.length === 0 ? <p className="empty">Hôm nay chưa có tin nào thuộc quy tắc.</p> : (
                <ul className="draft-list">
                  {done.map((t) => (
                    <li key={t.id} className="draft-item">
                      <strong><Link href={`/cases/${t.case_id}`}>{text(t.case_title)}</Link></strong>
                      <p><small>{t.mode === "dry_run" ? "Chạy thử (chưa gửi)" : "Đã gửi"} · {money(t.amount_minor)}{vnDateTime(t.created_at) ? ` · ${vnDateTime(t.created_at)}` : ""}{t.draft_status === "pending" ? " · tin vẫn chờ anh/chị gửi ở trên" : ""}</small></p>
                      {typeof t.body === "string" ? <pre className="content-box">{text(t.body)}</pre> : null}
                    </li>
                  ))}
                </ul>
              )}
            </Panel>
          ) : null}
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

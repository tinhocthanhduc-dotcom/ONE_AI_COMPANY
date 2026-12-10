import { isUuid } from "../lib/api.mjs";
import { ESCALATION, OUTCOMES } from "../lib/cases.mjs";
import { Nav, Notice } from "../lib/messages.js";
import { text } from "../lib/report.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

function vn(value) {
  if (!value) return "";
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? "" : d.toLocaleString("vi-VN", { timeZone: "Asia/Ho_Chi_Minh", dateStyle: "short", timeStyle: "short" });
}

function Act({ id, action, label, quiet, children }) {
  return (
    <form method="post" action="/actions/my" className="my-act">
      <input type="hidden" name="case_id" value={id} />
      <input type="hidden" name="action" value={action} />
      {children}
      <button type="submit" className={quiet ? "btn btn-quiet" : "btn"}>{label}</button>
    </form>
  );
}

// ONE-081 (ADR-0007 D7): a staff member's own cases, by deadline. Works on a phone: one card per case, big
// buttons. Only the person's own cases are shown; notifications stay inside ONE (no e-mail, no Zalo).
export default async function MyCases({ searchParams }) {
  const { ok, error } = await searchParams;
  const me = await load("/me");
  const data = await load("/org/my/cases");
  const body = data.status === 200 && data.body && typeof data.body === "object" ? data.body : {};
  const all = Array.isArray(body.cases) ? body.cases.filter((c) => isUuid(c?.id)) : [];
  const open = all.filter((c) => c.status === "open");
  const closed = all.filter((c) => c.status !== "open");
  const counts = body.counts || {};
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} />
      <h1>Việc của tôi</h1>
      <Notice ok={ok} error={error} />
      {data.status === 403 ? <p role="alert">Trang này dành cho nhân viên (operator) trở lên.</p> : null}
      {data.status !== 200 && data.status !== 403 ? <p role="alert">Không tải được (mã {data.status}).</p> : null}
      {data.status === 200 ? (
        <>
          <p>Đang có <strong>{Number(counts.open) || 0}</strong> việc · <strong>{Number(counts.new) || 0} việc mới</strong> chưa nhận · quá hạn {Number(counts.overdue) || 0}</p>
          {open.length === 0 ? <p className="empty">Bạn chưa có việc nào. Việc mới được giao sẽ hiện ở đây.</p> : (
            <ul className="rows my-cards">
              {open.map((c) => (
                <li key={c.id} className="row">
                  <div className="row-text">
                    <span className="row-meta">{c.accepted ? (c.started ? "Đang làm" : "Đã nhận") : <strong>Mới</strong>} · {text(c.department_name)} · {text(c.step_title)}</span>
                    <span className="row-title">{text(c.title)}</span>
                    <span className="row-meta">Hạn {vn(c.step_due_at) || "—"}{c.overdue ? <strong> (quá hạn)</strong> : null}{ESCALATION[c.escalation] ? ` · ${ESCALATION[c.escalation]}` : ""}</span>
                  </div>
                  <div className="my-actions">
                    {!c.accepted ? <Act id={c.id} action="accept" label="Nhận việc" /> : null}
                    {c.accepted && !c.started ? <Act id={c.id} action="start" label="Đang làm" quiet /> : null}
                    {c.promise ? (
                      <details>
                        <summary className="btn">Khách hứa trả</summary>
                        <Act id={c.id} action="promise" label="Ghi lời hứa">
                          <label>Ngày khách hứa trả <input type="date" name="promised_on" required /></label>
                          <label>Số tiền hứa (nếu có) <input name="amount_minor" inputMode="numeric" placeholder="VD 800.000" /></label>
                          <label>Ghi chú <input name="note" maxLength={500} /></label>
                        </Act>
                      </details>
                    ) : null}
                    {Array.isArray(c.staff_outcomes) && c.staff_outcomes.length ? (
                      <details>
                        <summary className="btn btn-quiet">Đóng Việc (ghi lý do)</summary>
                        <Act id={c.id} action="done" label="Đóng Việc">
                          <label>Kết quả <select name="outcome" required>{c.staff_outcomes.filter((o) => Object.hasOwn(OUTCOMES, o)).map((o) => <option key={o} value={o}>{OUTCOMES[o]}</option>)}</select></label>
                          <label>Lý do (bắt buộc) <input name="note" required maxLength={1000} /></label>
                        </Act>
                      </details>
                    ) : c.level === "A" ? <span className="row-meta">Đang chờ, hệ thống tự chuyển bước</span> : (
                      <details>
                        <summary className="btn btn-quiet">Báo xong</summary>
                        <Act id={c.id} action="done" label="Xác nhận xong">
                          <label>Ghi chú <input name="note" maxLength={1000} /></label>
                          <label>Số tiền đã thu (nếu có) <input name="amount_minor" inputMode="numeric" placeholder="VD 450.000" /></label>
                        </Act>
                      </details>
                    )}
                    <details>
                      <summary className="btn btn-quiet">Không làm được</summary>
                      <Act id={c.id} action="decline" label="Trả lại việc" quiet>
                        <label>Lý do (bắt buộc) <input name="note" required maxLength={1000} /></label>
                      </Act>
                    </details>
                  </div>
                </li>
              ))}
            </ul>
          )}
          {closed.length ? (
            <>
              <h2>Đã xong 7 ngày qua</h2>
              <ul>{closed.map((c) => <li key={c.id}>{text(c.title)} · {vn(c.closed_at)}</li>)}</ul>
            </>
          ) : null}
          <p><small>Email và số điện thoại trong ghi chú được che trước khi lưu. Không có gì gửi ra ngoài.</small></p>
        </>
      ) : null}
    </main>
  );
}

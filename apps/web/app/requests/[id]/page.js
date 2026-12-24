import Link from "next/link";
import { notFound } from "next/navigation";
import { isUuid } from "../../lib/api.mjs";
import { ESCALATION } from "../../lib/cases.mjs";
import { vnDateTime } from "../../lib/datetime.mjs";
import { ROLE_LABELS } from "../../lib/forms.mjs";
import { Nav, Notice } from "../../lib/messages.js";
import { PageHead } from "../../lib/PageParts.js";
import { text } from "../../lib/report.mjs";
import { STAGES, planView, progress, vnDay } from "../../lib/requests.mjs";
import { load } from "../../lib/session.js";
import { ItemRows } from "../../lib/requestviews.js";

export const dynamic = "force-dynamic";

// ONE-186 (CC2): one request, its Việc by round, and the owner's decision.
export default async function RequestDetail({ params, searchParams }) {
  const { id } = await params;
  if (!isUuid(id)) notFound();
  const { ok, error } = await searchParams;
  const me = await load("/me");
  const data = await load(`/org/requests/${id}`);
  if (data.status === 404) notFound();
  const r = data.status === 200 && data.body?.request && typeof data.body.request === "object" ? data.body.request : null;
  const items = Array.isArray(data.body?.cases) ? data.body.cases.filter((c) => isUuid(c?.id)) : [];
  const departments = Array.isArray(data.body?.departments) ? data.body.departments.filter((d) => typeof d?.key === "string") : [];
  const p = progress(r);
  const plan = planView(data.body?.plan);
  const briefApp = data.body?.brief_app === true;
  const names = Object.fromEntries(departments.map((d) => [d.key, d.name]));
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <p><Link href="/requests">← Yêu cầu giao phòng ban</Link></p>
      <Notice ok={ok} error={error} />
      {data.status === 403 ? <p role="alert">Chỉ admin/owner xem được trang này.</p> : null}
      {data.status !== 200 && data.status !== 403 ? <p role="alert">Không tải được (mã {data.status}).</p> : null}
      {r ? (
        <>
          <PageHead title={text(r.title)} intro={`Hạn ${vnDay(r.due_on)} · ${STAGES[r.stage] || ""}${Number.isInteger(r.rounds) && r.rounds > 1 ? ` · vòng ${r.rounds}` : ""}`} />
          {r.result ? <p><strong>Kết quả mong muốn:</strong> {text(r.result)}</p> : null}
          {r.decision_note ? <p><strong>Ghi chú của anh/chị:</strong> {text(r.decision_note)}</p> : null}
          <p>{p.line}</p>
          {p.percent !== null ? <span className="meter" aria-hidden="true"><span style={{ width: `${p.percent}%` }} className={p.overdue ? "meter-bar warn" : "meter-bar"} /></span> : null}
          <table>
            <thead><tr><th>Vòng</th><th>Việc</th><th>Phòng</th><th>Phụ trách</th><th>Bước · hạn</th><th>Trạng thái</th></tr></thead>
            <tbody>
              {items.map((c) => (
                <tr key={c.id}>
                  <td>{Number.isInteger(c.round) ? c.round : ""}</td>
                  <td><Link href={`/cases/${c.id}`}>{text(c.title)}</Link></td>
                  <td>{text(c.department_name)}</td>
                  <td>{c.assignee_label ? text(c.assignee_type === "agent" ? `Agent ${ROLE_LABELS[c.assignee_label] || c.assignee_label}` : c.assignee_label) : "Chưa giao"}</td>
                  <td>{text(c.step_title)}{c.step_due_at ? ` · ${vnDateTime(c.step_due_at)}` : ""}{c.overdue ? <strong> (quá hạn)</strong> : null}</td>
                  <td>{c.status === "open" ? (ESCALATION[c.escalation] || "Đang làm") : c.status === "done" ? "Xong" : "Đã hủy"}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {r.status === "open" ? (
            <>
              <section>
                <h2>Đề xuất của agent CEO</h2>
                {plan.state === "working" ? <p>Agent CEO đang đề xuất cách chia việc. Tải lại trang sau ít phút.</p> : null}
                {plan.state === "used" ? <p>Đã tạo Việc sau đề xuất gần nhất. Cần chia thêm thì nhờ agent đề xuất lại.</p> : null}
                {plan.state === "failed" ? <p role="alert">Lần đề xuất trước không thành. Anh/chị nhờ lại hoặc tự chia việc.</p> : null}
                {plan.state === "ready" ? (
                  <>
                    {plan.rationale ? <p>{text(plan.rationale)}</p> : null}
                    <ul>
                      {plan.items.map((i, n) => <li key={n}><strong>{text(names[i.department] || i.department)}:</strong> {text(i.title)}{i.why ? <small> · {text(i.why)}</small> : null}{i.app_brief ? <small> · brief nháp cho app Marketing</small> : null}{i.ai ? <small> · để AI làm</small> : null}</li>)}
                    </ul>
                    <p><small>Đây chỉ là đề xuất: chưa có Việc nào được tạo. Sửa hoặc xóa chữ ở các dòng bên dưới rồi bấm tạo.</small></p>
                  </>
                ) : null}
                {plan.state !== "working" ? (
                  <form method="post" action="/actions/requests">
                    <input type="hidden" name="op" value="plan" />
                    <input type="hidden" name="request_id" value={r.id} />
                    <button type="submit" className="btn-quiet">{plan.state === "none" ? "Nhờ agent CEO đề xuất cách chia" : "Nhờ agent CEO đề xuất lại"}</button> <small>Tốn phí model; agent đọc yêu cầu, ghi chú giao lại và các Việc đã có.</small>
                  </form>
                ) : null}
              </section>
              {r.stage === "review" ? (
                <section>
                  <h2>Nghiệm thu</h2>
                  <form method="post" action="/actions/requests">
                    <input type="hidden" name="op" value="decide" />
                    <input type="hidden" name="request_id" value={r.id} />
                    <input type="hidden" name="verdict" value="accept" />
                    <p><label>Ghi chú (không bắt buộc)<br /><textarea name="note" maxLength={1000} rows={2} cols={70} /></label></p>
                    <button type="submit">Đạt, nghiệm thu</button>
                  </form>
                  <h3>Chưa đạt: giao lại</h3>
                  <form method="post" action="/actions/requests">
                    <input type="hidden" name="op" value="decide" />
                    <input type="hidden" name="request_id" value={r.id} />
                    <input type="hidden" name="verdict" value="redo" />
                    <p><label>Còn thiếu gì<br /><textarea name="note" required maxLength={1000} rows={2} cols={70} /></label></p>
                    <ItemRows departments={departments} rows={3} prefill={plan.items} briefApp={briefApp} />
                    <button type="submit" className="btn-quiet">Giao lại vòng mới</button>
                  </form>
                </section>
              ) : (
                <section>
                  <h2>Thêm Việc</h2>
                  <form method="post" action="/actions/requests">
                    <input type="hidden" name="op" value="add" />
                    <input type="hidden" name="request_id" value={r.id} />
                    <ItemRows departments={departments} rows={3} prefill={plan.items} briefApp={briefApp} />
                    <button type="submit" className="btn-quiet">{plan.items.length ? "Tạo các Việc này" : "Thêm Việc"}</button>
                  </form>
                </section>
              )}
              <form method="post" action="/actions/requests">
                <input type="hidden" name="op" value="decide" />
                <input type="hidden" name="request_id" value={r.id} />
                <input type="hidden" name="verdict" value="cancel" />
                <p><button type="submit" className="btn-danger">Hủy yêu cầu</button> <small>Các Việc còn mở cũng bị hủy.</small></p>
              </form>
            </>
          ) : null}
        </>
      ) : null}
    </main>
  );
}

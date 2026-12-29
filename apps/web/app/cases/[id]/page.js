import Link from "next/link";
import { notFound } from "next/navigation";
import { isUuid } from "../../lib/api.mjs";
import { ESCALATION, EVENT_KINDS, LEVELS, OUTCOMES, agentWork, appTask } from "../../lib/cases.mjs";
import { Nav, Notice } from "../../lib/messages.js";
import { ROLE_LABELS } from "../../lib/forms.mjs";
import { appLink } from "../../lib/apps.mjs";
import { text } from "../../lib/report.mjs";
import { load } from "../../lib/session.js";
import { AssigneeOptions } from "../../lib/caseviews.js";
import { FLAGS, QUOTE_ROWS, money } from "../../lib/quote.mjs";
import { vnDateTime } from "../../lib/datetime.mjs";
import { caseList, reason } from "../../lib/restock.mjs";

export const dynamic = "force-dynamic";


// ONE-073: one case, its timeline and the moves its current step allows.
export default async function CaseDetail({ params, searchParams }) {
  const { id } = await params;
  if (!isUuid(id)) notFound();
  const { ok, error } = await searchParams;
  const me = await load("/me");
  const data = await load(`/org/cases/${id}`);
  if (data.status === 404) notFound();
  const c = data.status === 200 && data.body?.case && typeof data.body.case === "object" ? data.body.case : null;
  const events = Array.isArray(data.body?.events) ? data.body.events : [];
  const list = c?.status === "open" ? await load("/org/cases?view=open") : null;
  const people = Array.isArray(list?.body?.people) ? list.body.people.filter((p) => isUuid(p?.id)) : [];
  const agents = Array.isArray(list?.body?.agents) ? list.body.agents.filter((a) => isUuid(a?.id)) : [];
  // ONE-109: a step only its own action enters (e.g. "quoting") is not a plain move.
  // ONE-114: a Việc from a department app is done (and closed) in the app, never moved here.
  const next = Array.isArray(c?.next) && c?.form !== "app" ? c.next.filter((n) => typeof n?.key === "string" && n.form_only !== true) : [];
  const link = appLink(c?.app_link);
  const app = appTask(data.body, me.body?.role);
  const work = agentWork(data.body?.agent_work);
  const quote = data.body?.quote && Array.isArray(data.body.quote.lines) ? data.body.quote : null;
  const restock = caseList(data.body?.restock);
  const buying = c?.status === "open" && c.form === "restock" && me.body?.role === "owner" && restock !== null;
  const outcomes = Array.isArray(c?.outcomes) ? c.outcomes.filter((o) => Object.hasOwn(OUTCOMES, o)) : [];
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <p><Link href="/cases">← Việc</Link></p>
      <Notice ok={ok} error={error} />
      {data.status === 403 ? <p role="alert">Chỉ admin/owner xem được trang này.</p> : null}
      {data.status !== 200 && data.status !== 403 ? <p role="alert">Không tải được (mã {data.status}).</p> : null}
      {c ? (
        <>
          <h1>{text(c.title)}</h1>
          <p>{text(c.process_title)} · bước <strong>{text(c.step_title)}</strong> {c.level ? `(${LEVELS[c.level] || text(c.level)})` : ""} · phòng {text(c.department_name)}</p>
          <p>Phụ trách: {c.assignee_label ? text(c.assignee_type === "agent" ? `Agent ${ROLE_LABELS[c.assignee_label] || c.assignee_label}` : c.assignee_label) : "chưa giao"} · hạn bước {vnDateTime(c.step_due_at) || "—"}{c.overdue ? <strong> (quá hạn)</strong> : null}{c.due_at ? ` · hạn chung ${vnDateTime(c.due_at)}` : ""}</p>
          <p>Trạng thái: {c.status === "open" ? <strong>{ESCALATION[c.escalation] || "Đang làm"}</strong> : c.status === "done" ? `Xong${c.outcome_code ? ` – ${OUTCOMES[c.outcome_code] || text(c.outcome_code)}` : ""}` : "Đã hủy"}</p>
          {work ? (
            <p role="note">AI làm việc này: agent {ROLE_LABELS[work.role] || text(work.role)} {work.line}, agent {ROLE_LABELS[work.checker] || text(work.checker)} kiểm.{work.reason ? ` ${work.reason}.` : ""}{work.task ? <>{" "}<Link href={`/tasks/${work.task}`}>Xem kết quả</Link></> : null}</p>
          ) : null}
          {quote ? (
            <>
              <h2>Báo giá</h2>
              <table>
                <thead><tr><th>Mã</th><th>Sản phẩm</th><th>SL</th><th>Đơn giá</th><th>Giá niêm yết</th><th>Giá vốn</th><th>Tồn</th><th>Thành tiền</th></tr></thead>
                <tbody>
                  {quote.lines.map((l, i) => (
                    <tr key={i}><td>{text(l.code)}</td><td>{text(l.label)}</td><td>{Number(l.quantity) || 0}</td><td>{money(l.unit_price_minor)}</td>
                      <td>{money(l.list_price_minor)}</td><td>{money(l.cost_minor)}</td><td>{l.stock === null || l.stock === undefined ? "—" : Number(l.stock)}</td><td>{money(l.line_total_minor)}</td></tr>
                  ))}
                </tbody>
              </table>
              <p>Tổng <strong>{money(quote.total_minor)}</strong> · giá vốn {money(quote.cost_minor)} · lãi gộp {Number.isInteger(quote.margin_bp) ? `${(quote.margin_bp / 100).toLocaleString("vi-VN")}%` : "—"}</p>
              {Array.isArray(quote.flags) && quote.flags.length ? <p role="note">Cần chủ xem: {quote.flags.filter((f) => Object.hasOwn(FLAGS, f)).map((f) => FLAGS[f]).join(", ")}</p> : null}
              <p><small>Duyệt (→ Gửi báo giá) thì Việc quay lại người soạn để tự gửi khách. ONE không gửi gì.</small></p>
            </>
          ) : null}
          {c.status === "open" && (c.form === "quote" || (c.process_key === "quote" && ["owner_price", "approve"].includes(c.step_key))) ? (
            <>
              <h2>{c.form === "quote" ? "Nhập báo giá" : "Chủ chốt giá (ghi giá mới rồi chuyển người soạn gửi khách)"}</h2>
              <form method="post" action="/actions/cases">
                <input type="hidden" name="op" value="quote" />
                <input type="hidden" name="case_id" value={c.id} />
                {Array.from({ length: QUOTE_ROWS }, (_, i) => i + 1).map((n) => (
                  <p key={n}>
                    <label>Mã <input name={`code_${n}`} maxLength={100} size={12} required={n === 1} /></label>{" "}
                    <label>SL <input name={`qty_${n}`} inputMode="decimal" size={6} required={n === 1} /></label>{" "}
                    <label>Đơn giá <input name={`price_${n}`} inputMode="numeric" size={12} required={n === 1} /></label>
                  </p>
                ))}
                <label>Ghi chú <input name="note" maxLength={500} size={50} /></label> <button type="submit">Ghi báo giá</button>
              </form>
            </>
          ) : null}
          {restock ? (
            <>
              <h2>{restock.approved ? "Số lượng chủ đã duyệt" : "ONE đề xuất nhập"}</h2>
              <p>Nhà cung cấp <strong>{restock.supplier}</strong> · khoảng <strong>{restock.total}</strong> theo giá nhập gần nhất{restock.debt !== null ? ` · đang nợ ${money(restock.debt)}` : ""}</p>
              <form method="post" action="/actions/cases">
                <input type="hidden" name="op" value="restock" />
                <input type="hidden" name="case_id" value={c.id} />
                <table>
                  <thead><tr><th scope="col">Hàng</th><th scope="col">Số lượng nhập</th><th scope="col">Giá nhập gần nhất</th><th scope="col">Còn bán được</th><th scope="col">Đang về</th><th scope="col">Bán 30 ngày</th><th scope="col">Vì sao</th></tr></thead>
                  <tbody>{restock.lines.map((l) => (
                    <tr key={l.id}><td>{l.code} {l.label}</td>
                      <td>{buying ? <input name={`q_${l.id}`} defaultValue={l.quantity} inputMode="decimal" size={6} aria-label={`Số lượng nhập ${l.code || l.label}`} /> : l.quantity}</td>
                      <td>{l.cost}</td><td>{l.free}</td><td>{l.incoming}</td><td>{l.sold}</td><td>{reason(l)}</td></tr>
                  ))}</tbody>
                </table>
                {buying ? (
                  <>
                    <p><small>Để 0 hoặc trống nếu không nhập mã đó. Không nhập cả đợt thì chọn Hoàn thành, kết quả &ldquo;Không nhập đợt này&rdquo; bên dưới.</small></p>
                    <label>Ghi chú cho người đặt <input name="note" maxLength={500} size={50} /></label> <button type="submit">Duyệt nhập</button>
                  </>
                ) : null}
              </form>
              <p><small>ONE không tự đặt hàng: nhân viên đặt nhà cung cấp và ghi đơn mua trong phần mềm bán hàng, ONE theo dõi tới khi hàng về.</small></p>
            </>
          ) : null}
          {c.form === "plan" && c.status === "open" ? <p><a className="btn" href="/action-plans">Xem và duyệt kế hoạch</a> <small>Đóng Việc này không phải là duyệt: kế hoạch chưa duyệt thì app không nhận.</small></p> : null}
          {c.form === "app" ? (
            <>
              {c.status === "open" && app.canApprove ? (
                <form method="post" action="/actions/cases" className="inline">
                  <input type="hidden" name="op" value="app_approve" />
                  <input type="hidden" name="case_id" value={c.id} />
                  <button type="submit">Duyệt ngay trên ONE</button> <small>App làm đúng như nút duyệt trong app (có thể đăng bài).</small>
                </form>
              ) : null}
              {app.note ? <p role="status">{app.note}</p> : null}
              <p>{link ? <a className="btn" href={link} target="_blank" rel="noopener noreferrer">Mở việc này trong app</a> : null} <small>Làm trong app phòng ban. Xong ở app thì ONE tự đóng Việc này trong lượt đồng bộ kế tiếp.</small></p>
            </>
          ) : null}
          {c.status === "open" ? (
            <>
              {next.length ? <h2>Chuyển bước</h2> : null}
              {next.map((n) => (
                <form key={n.key} method="post" action="/actions/cases">
                  <input type="hidden" name="op" value="advance" />
                  <input type="hidden" name="case_id" value={c.id} />
                  <input type="hidden" name="to_step" value={n.key} />
                  <label>Ghi chú <input name="note" maxLength={1000} size={50} /></label>{" "}
                  {n.key === "done" && outcomes.length ? <label>Kết quả <select name="outcome">{outcomes.map((o) => <option key={o} value={o}>{OUTCOMES[o]}</option>)}</select></label> : null}{" "}
                  <button type="submit">→ {text(n.title)}</button>
                </form>
              ))}
              {c.to_quote === true ? (
                <form method="post" action="/actions/cases">
                  <input type="hidden" name="op" value="to_quote" />
                  <input type="hidden" name="case_id" value={c.id} />
                  <label>Khách cần gì <input name="note" maxLength={500} size={50} placeholder="VD máy in A3, hợp đồng mực 6 tháng" /></label>{" "}
                  <button type="submit">→ Chuyển sang báo giá</button>
                </form>
              ) : null}
              {c.promise ? (
                <>
                  <h2>Khách hứa trả</h2>
                  <form method="post" action="/actions/cases">
                    <input type="hidden" name="op" value="promise" />
                    <input type="hidden" name="case_id" value={c.id} />
                    <label>Ngày <input type="date" name="promised_on" required /></label>{" "}
                    <label>Số tiền <input name="amount_minor" inputMode="numeric" placeholder="VD 800.000" size={12} /></label>{" "}
                    <label>Ghi chú <input name="note" maxLength={500} size={30} /></label>{" "}
                    <button type="submit">Ghi lời hứa</button>
                  </form>
                </>
              ) : null}
              <h2>Ghi chú</h2>
              <form method="post" action="/actions/cases">
                <input type="hidden" name="op" value="note" />
                <input type="hidden" name="case_id" value={c.id} />
                <textarea name="note" required maxLength={1000} rows={2} cols={70} /> <button type="submit">Ghi</button>
              </form>
              <h2>Giao lại</h2>
              <form method="post" action="/actions/cases">
                <input type="hidden" name="op" value="assign" />
                <input type="hidden" name="case_id" value={c.id} />
                <select name="assignee" defaultValue=""><AssigneeOptions people={people} agents={agents} /></select> <button type="submit">Giao</button>
              </form>
              <details>
                <summary>Hủy Việc</summary>
                <form method="post" action="/actions/cases">
                  <input type="hidden" name="op" value="cancel" />
                  <input type="hidden" name="case_id" value={c.id} />
                  <label>Lý do <input name="note" maxLength={1000} size={50} /></label> <button type="submit">Hủy Việc này</button>
                </form>
              </details>
            </>
          ) : null}
          <h2>Dòng thời gian</h2>
          <ol>
            {events.map((e) => (
              <li key={String(e.id)}>{vnDateTime(e.created_at)} · {EVENT_KINDS[e.kind] || text(e.kind)}{e.to_step ? ` → ${text(e.to_step)}` : ""} · {e.actor_type === "system" ? "Hệ thống" : text(e.actor_label || e.actor_type)}{e.note ? <> · {text(e.note)}</> : null}</li>
            ))}
          </ol>
        </>
      ) : null}
    </main>
  );
}

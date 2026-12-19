import Link from "next/link";
import { isUuid } from "../lib/api.mjs";
import { AssigneeOptions } from "../lib/caseviews.js";
import { ESCALATION, LEVELS, STATE_VIEWS, VIEWS, department as pickDepartment, view as pickView } from "../lib/cases.mjs";
import { Nav, Notice } from "../lib/messages.js";
import { PageHead } from "../lib/PageParts.js";
import { ROLE_LABELS } from "../lib/forms.mjs";
import { text } from "../lib/report.mjs";
import { load } from "../lib/session.js";
import { vnDateTime } from "../lib/datetime.mjs";

export const dynamic = "force-dynamic";


// ONE-073 (ADR-0007 D2): work items that follow a process step by step until a result.
export default async function Cases({ searchParams }) {
  const { ok, error, view: raw, department: rawDept } = await searchParams;
  const current = pickView(raw);
  const dept = pickDepartment(rawDept);
  const me = await load("/me");
  const data = await load(`/org/cases?view=${current}${dept ? `&department=${dept}` : ""}`);
  const body = data.status === 200 && data.body && typeof data.body === "object" ? data.body : {};
  const counts = body.counts || {};
  const rows = Array.isArray(body.cases) ? body.cases.filter((c) => isUuid(c?.id)) : [];
  const people = Array.isArray(body.people) ? body.people.filter((p) => isUuid(p?.id)) : [];
  const agents = Array.isArray(body.agents) ? body.agents.filter((a) => isUuid(a?.id)) : [];
  const departments = Array.isArray(body.departments) ? body.departments.filter((d) => typeof d?.key === "string") : [];
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <PageHead title="Tất cả việc" intro="Mỗi Việc đi theo quy trình từng bước, có người phụ trách và hạn; quá hạn thì nhắc, báo CEO rồi chuyển chủ." />
      <Notice ok={ok} error={error} />
      {data.status === 403 ? <p role="alert">Chỉ admin/owner xem được trang này.</p> : null}
      {data.status !== 200 && data.status !== 403 ? <p role="alert">Không tải được (mã {data.status}).</p> : null}
      {data.status === 200 ? (
        <>
          <p>Đang mở <strong>{Number(counts.open) || 0}</strong> · quá hạn {Number(counts.overdue) || 0} · đã báo CEO {Number(counts.escalated) || 0} · <strong>chờ chủ {Number(counts.exceptions) || 0}</strong> · xong 7 ngày qua {Number(counts.done_7d) || 0}</p>
          <nav aria-label="Lọc Việc" className="chips filter">{Object.entries(VIEWS).map(([k, v]) => <Link key={k} href={`/cases?view=${k}`} className="chip" aria-current={k === current && !dept ? "true" : undefined}>{v}</Link>)}
            {STATE_VIEWS[current] ? <span className="chip" aria-current="true">{STATE_VIEWS[current]}</span> : null}
            {dept ? <span className="chip" aria-current="true">Phòng {text(departments.find((d) => d.key === dept)?.name) || dept} · <Link href={`/cases?view=${current}`}>bỏ lọc</Link></span> : null}</nav>
          {rows.length === 0 ? <p>Không có Việc nào.</p> : (
            <table>
              <thead><tr><th>Việc</th><th>Quy trình · bước</th><th>Phòng</th><th>Phụ trách</th><th>Hạn bước</th><th>Trạng thái</th></tr></thead>
              <tbody>
                {rows.map((c) => (
                  <tr key={c.id}>
                    <td><Link href={`/cases/${c.id}`}>{text(c.title)}</Link></td>
                    <td>{text(c.process_title)} · {text(c.step_title)} {c.level ? <small>({LEVELS[c.level] || text(c.level)})</small> : null}</td>
                    <td>{text(c.department_name)}</td>
                    <td>{c.assignee_label ? text(c.assignee_type === "agent" ? `Agent ${ROLE_LABELS[c.assignee_label] || c.assignee_label}` : c.assignee_label) : "—"}</td>
                    <td>{vnDateTime(c.step_due_at)}{c.overdue ? <strong> (quá hạn)</strong> : null}</td>
                    <td>{c.status === "open" ? (ESCALATION[c.escalation] || "Đang làm") : c.status === "done" ? "Xong" : "Đã hủy"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          <section>
            <h2>Giao một Việc</h2>
            <form method="post" action="/actions/cases">
              <input type="hidden" name="op" value="create" />
              <p><label>Việc cần làm <input name="title" required maxLength={200} size={60} /></label></p>
              <p><label>Phòng <select name="department" defaultValue="owner">{departments.map((d) => <option key={d.key} value={d.key}>{text(d.name)}</option>)}</select></label>{" "}
                <label>Giao cho <select name="assignee" defaultValue=""><AssigneeOptions people={people} agents={agents} /></select></label>{" "}
                <label>Hạn (giờ VN, không bắt buộc) <input type="datetime-local" name="due_at" /></label></p>
              <p><label>Ghi chú<br /><textarea name="note" maxLength={1000} rows={3} cols={70} /></label></p>
              <p><small>Quy trình «Việc giao tay»: người phụ trách làm (hạn 24 giờ hoặc hạn anh/chị đặt), rồi người giao nghiệm thu. Email và số điện thoại trong ghi chú được che trước khi lưu.</small></p>
              <button type="submit">Tạo Việc</button>
            </form>
          </section>
        </>
      ) : null}
    </main>
  );
}

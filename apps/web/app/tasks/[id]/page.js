import Link from "next/link";
import { notFound } from "next/navigation";
import { isUuid } from "../../lib/api.mjs";
import { reportView, text } from "../../lib/report.mjs";
import { Nav, Notice } from "../../lib/messages.js";
import { load } from "../../lib/session.js";

export const dynamic = "force-dynamic";

function Report({ view }) {
  return (
    <article>
      <h2>{view.kind}: {view.title}</h2>
      <p><small>{view.badge} · chi phí: {view.cost} · {view.createdAt}</small></p>
      <p>{view.summary}</p>
      <ul>{view.items.map((item, i) => <li key={i}><strong>{item.label}</strong> — <span style={{ whiteSpace: "pre-wrap" }}>{item.detail}</span></li>)}</ul>
      {view.sources.length ? (
        <>
          <h3>Nguồn</h3>
          <ol>
            {view.sources.map((s, i) => (
              <li key={i}>
                [{s.id}] {s.title} — {s.href ? <a href={s.href} rel="noopener noreferrer nofollow" target="_blank">{s.url}</a> : <span>{s.url} (link không hợp lệ)</span>}
              </li>
            ))}
          </ol>
        </>
      ) : null}
      {view.notes.length ? <ul>{view.notes.map((n, i) => <li key={i}>{n}</li>)}</ul> : null}
    </article>
  );
}

const QUEUEABLE = ["draft", "failed", "blocked", "changes"];
const CANCELLABLE = ["draft", "ready", "failed", "blocked", "changes"];

function Transition({ id, version, to, label }) {
  return (
    <form method="post" action="/actions/task-transition" style={{ display: "inline", marginRight: "1em" }}>
      <input type="hidden" name="task_id" value={id} />
      <input type="hidden" name="version" value={version} />
      <input type="hidden" name="to" value={to} />
      <button type="submit">{label}</button>
    </form>
  );
}

export default async function TaskReports({ params, searchParams }) {
  const { id } = await params;
  const { ok, error } = await searchParams;
  if (!isUuid(id)) notFound();
  const task = await load(`/org/tasks/${id}`);
  if (task.status === 404) notFound();
  const reports = await load(`/org/tasks/${id}/reports`);
  const me = await load("/me");
  const state = task.body?.state;
  const version = Number.isSafeInteger(task.body?.version) ? task.body.version : null;
  const operator = ["operator", "admin", "owner"].includes(me.body?.role);
  const rows = reports.status === 200 && Array.isArray(reports.body) ? reports.body : [];
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} />
      <p><Link href="/tasks">← Danh sách task</Link></p>
      <h1>{text(task.body?.title)}</h1>
      <Notice ok={ok} error={error} />
      <p>Trạng thái: {text(state)}{state === "ready" || state === "running" ? " (worker đang xử lý, tải lại trang sau vài giây)" : ""}</p>
      {operator && version ? (
        <div>
          {QUEUEABLE.includes(state) ? <Transition id={id} version={version} to="ready" label="Đưa vào hàng đợi" /> : null}
          {CANCELLABLE.includes(state) ? <Transition id={id} version={version} to="cancelled" label="Hủy task" /> : null}
        </div>
      ) : null}
      {reports.status !== 200 ? <p role="alert">Không tải được báo cáo (mã {reports.status}).</p> : null}
      {rows.length === 0 && reports.status === 200 ? <p>Chưa có báo cáo, hoặc báo cáo thuộc loại anh/chị không có quyền xem.</p> : null}
      {rows.map((row) => { const view = reportView(row); return <Report key={view.id} view={view} />; })}
    </main>
  );
}

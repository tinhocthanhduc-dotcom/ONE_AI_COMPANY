import Link from "next/link";
import { isUuid } from "../lib/api.mjs";
import { text } from "../lib/report.mjs";
import { Nav } from "../lib/messages.js";
import { PageHead } from "../lib/PageParts.js";
import { load } from "../lib/session.js";
import { TASK_STATES, vnShort } from "../lib/home.mjs";

const STATE_TONE = { done: "ok", failed: "bad", blocked: "bad", review: "warn", changes: "warn", running: "busy", ready: "busy" };

export const dynamic = "force-dynamic";

export default async function Tasks() {
  const me = await load("/me");
  const { status, body } = await load("/org/tasks?limit=100&order=desc");
  const tasks = status === 200 && Array.isArray(body) ? body : [];
  const role = me.body?.role;
  const canGive = role === "operator" || role === "admin" || role === "owner"; // POST /org/tasks is operator+
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <PageHead title="Việc đã giao" intro="Việc đã giao cho agent và kết quả; báo cáo cần gửi ra ngoài sẽ vào Chờ duyệt.">
        {canGive ? <Link href="/tasks/new" className="btn">Giao việc mới</Link> : null}
      </PageHead>
      {status !== 200 ? <p role="alert">Không tải được danh sách task (mã {status}).</p> : null}
      {status === 200 && tasks.length === 0 ? <p className="empty-box">Chưa giao việc nào.{canGive ? <> <Link href="/tasks/new">Giao việc đầu tiên</Link></> : null}</p> : null}
      {tasks.length ? (
        <section className="panel">
          <ul className="rows compact">
            {tasks.filter((t) => isUuid(t?.id)).map((t) => (
              <li key={t.id} className="row">
                <div className="row-text">
                  <Link href={`/tasks/${t.id}`} className="row-title">{text(t.title) || "(không tên)"}</Link>
                  <span className="row-meta">{vnShort(t.created_at)}</span>
                </div>
                <span className={`badge state-${STATE_TONE[t.state] || "idle"}`}>{TASK_STATES[t.state] || text(t.state)}</span>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
    </main>
  );
}

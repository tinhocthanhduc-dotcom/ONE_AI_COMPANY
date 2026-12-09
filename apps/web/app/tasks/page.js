import Link from "next/link";
import { isUuid } from "../lib/api.mjs";
import { text } from "../lib/report.mjs";
import { Nav } from "../lib/messages.js";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

export default async function Tasks() {
  const me = await load("/me");
  const { status, body } = await load("/org/tasks?limit=100&order=desc");
  const tasks = status === 200 && Array.isArray(body) ? body : [];
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} />
      <h1>Task</h1>
      {status !== 200 ? <p role="alert">Không tải được danh sách task (mã {status}).</p> : null}
      <ul>
        {tasks.filter((t) => isUuid(t?.id)).map((t) => (
          <li key={t.id}><Link href={`/tasks/${t.id}`}>{text(t.title)}</Link> · {text(t.state)}</li>
        ))}
      </ul>
    </main>
  );
}

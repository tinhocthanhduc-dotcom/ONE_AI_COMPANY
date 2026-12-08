import Link from "next/link";
import { isUuid } from "../lib/api.mjs";
import { Nav, Notice } from "../lib/messages.js";
import { ROLE_LABELS, WEB_DECIDABLE } from "../lib/forms.mjs";
import { text } from "../lib/report.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

const ACTIONS = { "ceo.subtask": "CEO đề xuất task con" };

export default async function Approvals({ searchParams }) {
  const { ok, error } = await searchParams;
  const me = await load("/me");
  const pending = await load("/org/approvals?status=pending&limit=100");
  const rows = pending.status === 200 && Array.isArray(pending.body) ? pending.body.filter((r) => isUuid(r?.id)) : [];
  const admin = ["admin", "owner"].includes(me.body?.role);
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} />
      <h1>Chờ duyệt</h1>
      <Notice ok={ok} error={error} />
      {pending.status !== 200 ? <p role="alert">Không tải được danh sách (mã {pending.status}).</p> : null}
      {rows.length === 0 && pending.status === 200 ? <p>Không có việc chờ duyệt.</p> : null}
      {rows.map((r) => {
        const p = r.action_payload && typeof r.action_payload === "object" ? r.action_payload : {};
        return (
          <article key={r.id}>
            <h2>{ACTIONS[r.action_type] || text(r.action_type)}</h2>
            {r.action_type === "ceo.subtask" ? (
              <ul>
                <li>Tiêu đề: {text(p.title)}</li>
                <li>Giao cho: {ROLE_LABELS[p.role_key] || text(p.role_key)}</li>
                <li>Mô tả: {text(p.brief)}</li>
                <li>Ưu tiên: {text(p.priority)}</li>
              </ul>
            ) : <p>{text(JSON.stringify(p)).slice(0, 2000)}</p>}
            <p><small>Hết hạn: {text(r.expires_at)} · {isUuid(r.task_id) ? <Link href={`/tasks/${r.task_id}`}>task gốc</Link> : null}</small></p>
            {!WEB_DECIDABLE.includes(r.action_type) ? <p>Loại này chỉ xem trên web; duyệt bằng quy trình riêng sau khi xem đủ nội dung.</p> : admin ? ["approved", "rejected"].map((d) => (
              <form key={d} method="post" action="/actions/approval-decide" style={{ display: "inline", marginRight: "1em" }}>
                <input type="hidden" name="approval_id" value={r.id} />
                <input type="hidden" name="decision" value={d} />
                <button type="submit">{d === "approved" ? "Duyệt" : "Từ chối"}</button>
              </form>
            )) : <p>Chỉ admin/owner duyệt được.</p>}
          </article>
        );
      })}
    </main>
  );
}

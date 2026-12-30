import Link from "next/link";
import { plansView } from "../lib/actionplans.mjs";
import { vnToday } from "../lib/contentplanview.mjs";
import { Nav, Notice } from "../lib/messages.js";
import { LoadError, PageHead, Panel } from "../lib/PageParts.js";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

// ONE-239 (ADR-0010): the one gate between ONE's plans and the two apps.
function Pending({ p, owner }) {
  return (
    <Panel id={`ke-hoach-${p.id}`} title={p.title}>
      <p className={p.lastDay || p.late ? "note-warn" : "row-meta"}>
        {p.late ? "Đã quá hạn duyệt: kế hoạch sẽ tự bỏ trong ít phút." : p.lastDay ? "Hôm nay là hạn cuối. Không duyệt thì kế hoạch tự bỏ." : `Hạn duyệt ${p.until}. Quá hạn thì kế hoạch tự bỏ, app không nhận gì.`}
      </p>
      <form method="post" action="/actions/action-plan-decide" className="money-form morning-form">
        <input type="hidden" name="plan_id" value={p.id} />
        {p.channels.map((c) => (
          <details key={c.key} open={p.total <= 12}>
            <summary><span><strong>{c.label}</strong>: {c.items.length} mục (App Marketing làm)</span></summary>
            <ul className="rows">
              {c.items.map((i) => (
                <li key={i.id} className="row">
                  {i.past ? null : <input type="checkbox" name="item" value={i.id} defaultChecked={!i.clash} disabled={!owner} aria-label={`Giao: ${i.day} ${i.topic}`} />}
                  <div className="row-text">
                    <span className="row-title">{i.day} · {i.topic}</span>
                    {i.note ? <span className="row-meta">{i.note}</span> : null}
                    {i.clash && !i.past ? <span className="note-warn">{i.clash}</span> : null}
                    {i.past ? <span className="note-warn">Đã qua ngày, không giao nữa</span> : null}
                  </div>
                </li>
              ))}
            </ul>
          </details>
        ))}
        {p.targets.length ? (
          <>
            <label className="check"><input type="checkbox" name="targets" value="1" defaultChecked disabled={!owner} /> <span><strong>Chỉ tiêu từng nhân viên bán hàng</strong> (App Bán hàng nhận)</span></label>
            <table>
              <thead><tr><th scope="col">Nhân viên</th><th scope="col">Chỉ tiêu</th><th scope="col">Mức</th></tr></thead>
              <tbody>{p.targets.map((t, n) => <tr key={n}><td>{t.name}</td><td>{t.title}</td><td>{t.amount}</td></tr>)}</tbody>
            </table>
          </>
        ) : null}
        <p className="row-meta">Bỏ chọn dòng nào thì dòng đó không giao. Muốn đổi chữ hoặc ngày thì <Link href="/content-plan">sửa ở Lịch nội dung</Link> trước rồi quay lại duyệt.</p>
        {owner ? (
          <div className="my-actions">
            <button type="submit" name="decision" value="approve" className="btn">Duyệt, giao cho app</button>
            <button type="submit" name="decision" value="reject" className="btn btn-quiet">Không duyệt cả bản</button>
          </div>
        ) : <p className="row-meta">Chỉ chủ duyệt được.</p>}
      </form>
    </Panel>
  );
}

export default async function ActionPlans({ searchParams }) {
  const { ok, error } = await searchParams;
  const me = await load("/me");
  const role = me.body?.role;
  const admin = role === "admin" || role === "owner";
  const res = admin ? await load("/org/action-plans") : { status: 403 };
  const view = plansView(res, vnToday());
  return (
    <main>
      <Nav role={role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <PageHead title="Kế hoạch chờ duyệt" intro="Việc ONE đề xuất giao thêm cho hai app. Chưa duyệt thì app chưa nhận gì; phần app tự làm vẫn chạy bình thường." />
      <Notice ok={ok} error={error} />
      <LoadError status={res.status} forbidden="Chỉ admin và chủ xem được trang này." />
      {view ? (
        <>
          {view.pending.map((p) => <Pending key={p.id} p={p} owner={role === "owner"} />)}
          {view.pending.length ? null : <p className="empty-box">{view.autoOff ? "Không có kế hoạch nào chờ duyệt. Kế hoạch tháng và tuần ONE tự lập đang tắt; chủ bật lại ở Thiết lập, mục Bắt đầu." : "Không có kế hoạch nào chờ duyệt. ONE lập kế hoạch tháng từ ngày 25, và giao bù từ thứ Tư khi khách hỏi chậm hơn chỉ tiêu."}</p>}
          {view.recent.length ? (
            <Panel title="Đã trả lời gần đây">
              <ul className="rows">
                {view.recent.map((p) => <li key={p.id} className="row"><div className="row-text"><span className="row-title">{p.title}: {p.status}</span><span className="row-meta">{p.detail}</span></div></li>)}
              </ul>
            </Panel>
          ) : null}
        </>
      ) : null}
    </main>
  );
}

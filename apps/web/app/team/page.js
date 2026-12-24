import Link from "next/link";
import { vnDateTime, vnTime } from "../lib/datetime.mjs";
import { Nav } from "../lib/messages.js";
import { LoadError, PageHead, Panel } from "../lib/PageParts.js";
import { load } from "../lib/session.js";
import { teamView } from "../lib/team.mjs";

export const dynamic = "force-dynamic";

function Lines({ items, total, empty, time = vnDateTime }) {
  if (!items.length) return <p className="empty">{empty}</p>;
  return (
    <>
      <ul className="team-lines">
        {items.map((i, n) => (
          <li key={n}>
            <strong>{i.role}</strong>: {i.href ? <Link href={i.href}>{i.title}</Link> : i.title}
            {i.note ? <span className="team-note">{i.note}</span> : null}
            {i.at ? <small> {time(i.at)}</small> : null}
          </li>
        ))}
      </ul>
      {total > items.length ? <p><small>Còn {total - items.length} mục nữa.</small></p> : null}
    </>
  );
}

// ONE-212: the AI team today: four questions answered by code, who is doing what, and a timeline of results.
export default async function Team() {
  const me = await load("/me");
  const data = await load("/org/team");
  const v = data.status === 200 ? teamView(data.body) : null;
  const waiting = v ? v.decide.reduce((sum, d) => sum + d.count, 0) : 0;
  const stuck = v ? v.stuck.total + v.stuck.noBudget.length : 0;
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <PageHead title="Đội AI hôm nay" intro="Agent nào đang làm gì, ra kết quả gì, kẹt ở đâu. Số do hệ thống đếm." />
      <LoadError status={data.status} forbidden="Chỉ admin/owner xem được trang này." />
      {v ? (
        <>
          <nav className="chips filter" aria-label="Câu hỏi nhanh">
            <a className="chip" href="#can-quyet">Cần tôi quyết gì? ({waiting})</a>
            <a className="chip" href="#ket">Kẹt ở đâu? ({stuck})</a>
            <a className="chip" href="#xong">Hôm nay xong gì? ({v.done.total})</a>
            <a className="chip" href="#dang-lam">Đang làm gì? ({v.doing.total})</a>
          </nav>
          <Panel id="can-quyet" title="Cần anh/chị quyết">
            {v.decide.length ? (
              <ul className="team-lines">{v.decide.map((d) => <li key={d.key}><Link href={d.href}><strong>{d.count}</strong> {d.label}</Link></li>)}</ul>
            ) : <p className="empty">Không có gì chờ anh/chị.</p>}
          </Panel>
          <Panel id="ket" title="Đang kẹt">
            {v.stuck.noBudget.length ? <p role="note">Hết ngân sách AI: {v.stuck.noBudget.join(", ")}. <Link href="/costs">Xem chi phí AI</Link></p> : null}
            {v.stuck.items.length || !v.stuck.noBudget.length ? <Lines items={v.stuck.items} total={v.stuck.total} empty="Không có việc nào kẹt." /> : null}
          </Panel>
          <Panel id="xong" title="Xong hôm nay"><Lines items={v.done.items} total={v.done.total} empty="Hôm nay chưa có kết quả nào." time={vnTime} /></Panel>
          <Panel id="dang-lam" title="Đang làm"><Lines items={v.doing.items} total={v.doing.total} empty="Không agent nào đang làm." /></Panel>
          <Panel title="Từng agent">
            <table>
              <thead><tr><th>Agent</th><th>Trạng thái</th><th>Đang làm</th><th>Xong hôm nay</th><th>Xong gần nhất</th></tr></thead>
              <tbody>
                {v.agents.map((a) => (
                  <tr key={a.id}><td>{a.role}</td><td><span className={`badge ${a.tone}`}>{a.label}</span></td><td>{a.now || "—"}</td><td>{a.runs}</td><td>{vnDateTime(a.lastAt) || "Chưa chạy"}</td></tr>
                ))}
              </tbody>
            </table>
          </Panel>
          <Panel title="Dòng việc 3 ngày qua"><Lines items={v.feed} total={0} empty="Chưa có hoạt động nào." /></Panel>
        </>
      ) : null}
    </main>
  );
}

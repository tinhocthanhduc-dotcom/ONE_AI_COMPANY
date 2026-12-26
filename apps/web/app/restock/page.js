import Link from "next/link";
import { vnDate } from "../lib/datetime.mjs";
import { Nav, Notice } from "../lib/messages.js";
import { LoadError, PageHead, Panel } from "../lib/PageParts.js";
import { text } from "../lib/report.mjs";
import { pageView, reason } from "../lib/restock.mjs";
import { maybeVnd } from "../lib/revenue.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

// ONE-226: what is running out, by supplier; the cases waiting for the owner; goods on the way; money owed to suppliers.
export default async function Restock({ searchParams }) {
  const { ok, error } = await searchParams;
  const me = await load("/me");
  const role = me.body?.role;
  const nav = <Nav role={role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />;
  if (role !== "admin" && role !== "owner") {
    return <main>{nav}<h1>Nhập hàng</h1><p role="alert">Chỉ admin và chủ xem được trang này.</p></main>;
  }
  const res = await load("/org/restock");
  const v = pageView(res);
  return (
    <main>
      {nav}
      <PageHead title="Nhập hàng" intro="ONE nhìn tốc độ bán, hàng dùng khi sửa máy, hàng đang về và thời gian giao của từng nhà cung cấp để nhắc nhập. Chủ duyệt xong thì nhân viên đặt trong phần mềm bán hàng; ONE không tự đặt hàng." />
      <Notice ok={ok} error={error} />
      <LoadError status={res.status} />
      {v && !v.hasStock ? <p className="empty-box">Chưa có nguồn tồn kho. <Link href="/sources">Kết nối ở Nguồn dữ liệu</Link> thì ONE mới nhắc nhập hàng được.</p> : null}
      {v && v.hasStock ? (
        <>
          {!v.fresh ? <p className="note-warn">Số tồn kho đã dừng hơn 24 giờ nên ONE tạm không mở đề xuất mới. <Link href="/sources">Xem nguồn dữ liệu</Link>.</p> : null}
          {v.cases.length ? (
            <Panel title={`Đang xử lý (${v.cases.length})`}>
              <ul className="rows">
                {v.cases.map((c) => (
                  <li key={c.id} className="row"><div className="row-text">
                    <Link href={`/cases/${c.id}`} className="row-title">{text(c.title)}</Link>
                    <span className="row-meta">{text(c.step_title)} · {maybeVnd(c.total_minor)}{c.overdue === true ? " · quá hạn" : ""}</span>
                  </div></li>
                ))}
              </ul>
            </Panel>
          ) : null}
          <Panel title="Hàng sắp hết theo nhà cung cấp">
            {v.suppliers.length === 0 ? <p className="empty">Không có mã nào sắp hết.</p> : v.suppliers.map((s) => (
              <details key={s.key} open={v.suppliers.length === 1}>
                <summary><span><strong>{s.name}</strong>: {s.count} mã, khoảng {s.total}</span></summary>
                <table>
                  <thead><tr><th scope="col">Hàng</th><th scope="col">Nên nhập</th><th scope="col">Còn bán được</th><th scope="col">Đang về</th><th scope="col">Bán 30 ngày</th><th scope="col">Vì sao</th></tr></thead>
                  <tbody>{s.lines.map((l) => (
                    <tr key={l.id}><td>{l.code} {l.label}</td><td>{l.quantity}</td><td>{l.free}</td><td>{l.incoming}</td><td>{l.sold}</td><td>{reason(l)}</td></tr>
                  ))}</tbody>
                </table>
                {s.count > s.lines.length ? <p className="row-meta">Còn {s.count - s.lines.length} mã nữa.</p> : null}
              </details>
            ))}
            <p><small>Mỗi giờ ONE mở một Việc cho mỗi nhà cung cấp có hàng sắp hết. Số nên nhập đủ bán khoảng 30 ngày sau khi hàng về. Mã chỉ bán một ngày trong 90 ngày thì chỉ nhắc khi dưới mức tối thiểu.</small></p>
          </Panel>
          {v.coming.length ? (
            <Panel title={`Hàng đang về (${v.coming.length})`}>
              <table>
                <thead><tr><th scope="col">Đơn mua</th><th scope="col">Nhà cung cấp</th><th scope="col">Ngày đặt</th><th scope="col">Dự kiến về</th><th scope="col">Tiền</th></tr></thead>
                <tbody>{v.coming.map((p, i) => (
                  <tr key={i}><td>{text(p.number) || "—"}{p.status === "partial" ? " (đã về một phần)" : ""}</td><td>{text(p.supplier_name) || "—"}</td><td>{vnDate(p.ordered_on) || "—"}</td>
                    <td>{vnDate(p.expected_on) || "—"}{p.late === true ? <strong> (trễ)</strong> : null}</td><td>{maybeVnd(p.total_minor)}</td></tr>
                ))}</tbody>
              </table>
            </Panel>
          ) : null}
          {v.owedTotal !== null ? (
            <Panel title={`Còn nợ nhà cung cấp: ${maybeVnd(v.owedTotal)}`}>
              {v.owed.length ? <ul className="rows">{v.owed.map((o, i) => <li key={i} className="row"><div className="row-text"><span className="row-title">{text(o.name)}</span><span className="row-meta">{maybeVnd(o.remaining_minor)}</span></div></li>)}</ul> : <p className="empty">Không nợ nhà cung cấp nào.</p>}
            </Panel>
          ) : null}
        </>
      ) : null}
    </main>
  );
}

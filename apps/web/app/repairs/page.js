import Link from "next/link";
import { vnDate } from "../lib/datetime.mjs";
import { Nav } from "../lib/messages.js";
import { LoadError, PageHead, Panel } from "../lib/PageParts.js";
import { pageView } from "../lib/repairs.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

function Rows({ items, empty }) {
  if (!items.length) return <p className="empty">{empty}</p>;
  return (
    <ul className="rows">
      {items.map((i, n) => (
        <li key={n} className="row"><div className="row-text">
          {i.href ? <Link href={i.href} className="row-title">{i.title}</Link> : <span className="row-title">{i.title}</span>}
          <span className="row-meta">{i.until ? `Hết ${vnDate(i.until)} · ` : ""}{i.meta}{i.href ? " · đã có Việc" : ""}</span>
        </div></li>
      ))}
    </ul>
  );
}

// ONE-227: repair quotes without an answer, machines not collected, late tickets, warranties about to end.
export default async function Repairs() {
  const me = await load("/me");
  const role = me.body?.role;
  const nav = <Nav role={role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />;
  if (role !== "admin" && role !== "owner") {
    return <main>{nav}<h1>Sửa máy</h1><p role="alert">Chỉ admin và chủ xem được trang này.</p></main>;
  }
  const res = await load("/org/repairs");
  const v = pageView(res);
  return (
    <main>
      {nav}
      <PageHead title="Sửa máy" intro="Những chỗ tiền hoặc khách hay bị quên trong khâu sửa máy. ONE mở Việc cho nhân viên gọi khách; Việc tự đóng khi phần mềm ghi khách trả lời, lấy máy hoặc có hẹn mới. ONE không tự nhắn khách." />
      <LoadError status={res.status} />
      {v && !v.known ? <p className="empty-box">Chưa có phiếu đang mở. Phần mềm bán hàng cần bản mới có báo phiếu sửa cho ONE; <Link href="/sources">xem nguồn Phiếu dịch vụ</Link>.</p> : null}
      {v?.known ? (
        <>
          {!v.fresh ? <p className="note-warn">Số phiếu đã dừng hơn 24 giờ nên ONE tạm không mở hay đóng Việc. <Link href="/sources">Xem nguồn dữ liệu</Link>.</p> : null}
          <p>Đang làm {v.counts.open} phiếu · chờ khách trả lời {v.counts.waiting} · chờ trả máy {v.counts.ready}</p>
          <Panel title={`Báo giá sửa chờ khách từ 3 ngày (${v.quotes.length})`}><Rows items={v.quotes} empty="Không có báo giá nào chờ lâu." /></Panel>
          <Panel title={`Máy chờ trả từ 3 ngày (${v.ready.length})`}><Rows items={v.ready} empty="Không có máy nào chờ lâu." /></Panel>
          <Panel title={`Phiếu trễ hẹn từ 1 ngày (${v.late.length})`}><Rows items={v.late} empty="Không có phiếu nào trễ." /></Panel>
        </>
      ) : null}
      {v ? <Panel title={`Sắp hết bảo hành trong 14 ngày (${v.warranties.length})`}><Rows items={v.warranties} empty="Không có máy nào sắp hết bảo hành." /></Panel> : null}
    </main>
  );
}

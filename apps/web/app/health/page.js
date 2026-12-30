import Link from "next/link";
import { healthView } from "../lib/health.mjs";
import { Nav } from "../lib/messages.js";
import { LoadError, PageHead, Panel } from "../lib/PageParts.js";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

// ONE-217: the worker, the data sources and the connected apps on one page; broken parts first.
export default async function Health() {
  const me = await load("/me");
  const data = await load("/org/health");
  const h = healthView(data);
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <PageHead title="Sức khỏe hệ thống" intro="ONE tự kiểm bộ chạy nền, nguồn dữ liệu và app kết nối. Chỗ hỏng cũng hiện ở Hôm nay và bản tin sáng." />
      <LoadError status={data.status} forbidden="Chỉ admin/owner xem được trang này." />
      {h ? (
        <>
          {h.problems.length ? (
            <div role="alert"><strong>Có {h.problems.length} vấn đề cần xử lý</strong><ul>{h.problems.map((p, i) => <li key={i}>{p}</li>)}</ul></div>
          ) : <p>Mọi phần đang chạy tốt.</p>}
          <p className="row-meta">Kiểm lúc {h.checkedAt}. Tải lại trang để kiểm lại.</p>
          <Panel title="Bộ chạy nền">
            <p>{h.workerAlive ? "Đang chạy" : "Không báo nhịp"} · nhịp cuối {h.lastBeat || "chưa có"}</p>
            {h.steps.length ? (
              <table>
                <thead><tr><th>Bước lỗi trong 2 giờ qua</th><th>Lần cuối</th><th className="num">Tổng số lần</th><th>Mã lỗi cho kỹ thuật</th></tr></thead>
                <tbody>{h.steps.map((s, i) => <tr key={i}><td>{s.step}</td><td>{s.at}</td><td className="num">{s.failures}</td><td><code>{s.cause || "chưa ghi được"}</code></td></tr>)}</tbody>
              </table>
            ) : <p className="empty">Không có bước nào lỗi trong 2 giờ qua.</p>}
          </Panel>
          <Panel title="Nguồn dữ liệu" actions={<Link href="/sources">Nguồn dữ liệu</Link>}>
            {h.sources.length ? (
              <table>
                <thead><tr><th>Nguồn</th><th>Tình trạng</th><th>Đồng bộ lần cuối</th></tr></thead>
                <tbody>{h.sources.map((s, i) => <tr key={i}><td>{s.name}</td><td>{s.state}</td><td>{s.synced}</td></tr>)}</tbody>
              </table>
            ) : <p className="empty">Không có nguồn nào lỗi hoặc chậm.</p>}
          </Panel>
          <Panel title="App kết nối">
            {h.apps.length ? (
              <table>
                <thead><tr><th>App</th><th>Tình trạng</th><th>Gọi về ONE lần cuối</th></tr></thead>
                <tbody>{h.apps.map((a, i) => <tr key={i}><td>{a.name}</td><td>{a.silent ? "Im lặng quá 3 giờ" : "Đang gọi về"}</td><td>{a.used}</td></tr>)}</tbody>
              </table>
            ) : <p className="empty">Chưa có app nào kết nối.</p>}
          </Panel>
        </>
      ) : null}
    </main>
  );
}

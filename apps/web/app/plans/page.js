import Link from "next/link";
import { isUuid } from "../lib/api.mjs";
import { Nav, Notice } from "../lib/messages.js";
import { FILTERS, PLAN_STATUS, filterOf } from "../lib/plans.mjs";
import { text } from "../lib/report.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

function day(value) {
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return "—";
  const [y, m, d] = value.split("-");
  return `${d}/${m}/${y}`;
}

function Change({ id, filter, status, label, quiet }) {
  return (
    <form method="post" action="/actions/plans" className="inline">
      <input type="hidden" name="plan_id" value={id} />
      <input type="hidden" name="filter" value={filter} />
      <input type="hidden" name="status" value={status} />
      <button type="submit" className={quiet ? "btn btn-quiet" : "btn"}>{label}</button>
    </form>
  );
}

// ONE-087 (ADR-0007 C07, PROCESSES P5): recurring ink plans inferred from the order history. A suggested plan
// starts only after the owner confirms it; then ONE opens a "Giao mực" case a few days before each due date.
export default async function Plans({ searchParams }) {
  const { ok, error, status } = await searchParams;
  const filter = filterOf(status);
  const me = await load("/me");
  const data = await load(`/org/recurring-plans?status=${filter}`);
  const body = data.status === 200 && data.body && typeof data.body === "object" ? data.body : {};
  const plans = Array.isArray(body.plans) ? body.plans.filter((p) => isUuid(p?.id)) : [];
  const counts = body.counts || {};
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} />
      <h1>Gói mực định kỳ</h1>
      <Notice ok={ok} error={error} />
      {data.status === 403 ? <p role="alert">Chỉ admin/owner xem được trang này.</p> : null}
      {data.status !== 200 && data.status !== 403 ? <p role="alert">Không tải được (mã {data.status}).</p> : null}
      {data.status === 200 ? (
        <>
          <p>ONE đoán chu kỳ từ lịch sử đơn (khách mua cùng một loại mực đều đặn ít nhất 3 lần). Gói <strong>Đề xuất</strong> chỉ chạy khi anh xác nhận; gói <strong>Đang chạy</strong> được mở Việc giao mực trước hạn {Number(body.lead_days) || 3} ngày. Không có gì gửi cho khách.</p>
          <p>
            {Object.entries(FILTERS).map(([k, label]) => (
              <span key={k}>{k === filter ? <strong>{label}</strong> : <Link href={`/plans?status=${k}`}>{label}</Link>}{Object.hasOwn(PLAN_STATUS, k) ? ` (${Number(counts[k]) || 0})` : ""} · </span>
            ))}
          </p>
          <form method="post" action="/actions/plans">
            <input type="hidden" name="op" value="infer" />
            <input type="hidden" name="filter" value={filter} />
            <button type="submit" className="btn btn-quiet">Đoán lại ngay từ dữ liệu</button>
          </form>
          {plans.length === 0 ? <p className="empty">Chưa có gói nào ở mục này.</p> : (
            <table>
              <thead><tr><th>Khách</th><th>Mực</th><th>SL / kỳ</th><th>Chu kỳ</th><th>Lần mua cuối</th><th>Kỳ tới</th><th>Trạng thái</th><th>Thao tác</th></tr></thead>
              <tbody>
                {plans.map((p) => (
                  <tr key={p.id}>
                    <td>{text(p.customer)}</td>
                    <td>{text(p.product_code)} {text(p.product)}</td>
                    <td>{Number(p.quantity) || 0}</td>
                    <td>{Number(p.cycle_days) || 0} ngày{p.basis === "owner" ? " (anh đặt)" : ` · ${Number(p.orders_seen) || 0} lần mua`}</td>
                    <td>{day(p.last_order_on)}</td>
                    <td>{day(p.next_due)}{p.open_case ? " · đang có Việc" : ""}</td>
                    <td>{PLAN_STATUS[p.status] || text(p.status)}</td>
                    <td>
                      {p.status !== "active" ? <Change id={p.id} filter={filter} status="active" label={p.status === "suggested" ? "Xác nhận" : "Chạy lại"} /> : <Change id={p.id} filter={filter} status="paused" label="Tạm dừng" quiet />}
                      {p.status !== "dismissed" ? <Change id={p.id} filter={filter} status="dismissed" label="Bỏ" quiet /> : null}
                      <form method="post" action="/actions/plans" className="inline">
                        <input type="hidden" name="plan_id" value={p.id} />
                        <input type="hidden" name="filter" value={filter} />
                        <label>Chu kỳ <input name="cycle_days" inputMode="numeric" size={4} required /></label> <button type="submit" className="btn btn-quiet">Đặt</button>
                      </form>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </>
      ) : null}
    </main>
  );
}

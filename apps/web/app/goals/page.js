import Link from "next/link";
import { SOURCE, STATUS, figure, month as pickMonth, shiftMonth, vnd } from "../lib/goals.mjs";
import { vnToday } from "../lib/forms.mjs";
import { Nav, Notice } from "../lib/messages.js";
import { PageHead } from "../lib/PageParts.js";
import { text } from "../lib/report.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

const PERIOD = { past: "Tháng đã qua", current: "Tháng này", future: "Tháng tới" };

function Hidden({ m, op }) {
  return <><input type="hidden" name="month" value={m} /><input type="hidden" name="op" value={op} /></>;
}

// ONE-079 (ADR-0007 D4, C02): the owner sets the month's goals; the CEO splits them into a target per KPI
// with a fixed formula; every actual is computed by code. Admin reads, only the owner changes anything.
export default async function Goals({ searchParams }) {
  const { ok, error, month: raw } = await searchParams;
  const m = pickMonth(raw) || vnToday().slice(0, 7);
  const me = await load("/me");
  const owner = me.body?.role === "owner";
  const data = await load(`/org/goals/${m}`);
  const body = data.status === 200 && data.body && typeof data.body === "object" ? data.body : {};
  const goals = Array.isArray(body.goals) ? body.goals.filter((g) => typeof g?.key === "string") : [];
  const items = Array.isArray(body.kpis) ? body.kpis.filter((k) => typeof k?.key === "string") : [];
  const names = body.departments && typeof body.departments === "object" ? body.departments : {};
  const departments = [...new Set(items.map((k) => k.department))];
  const missing = Array.isArray(body.not_measured) ? body.not_measured : [];
  const writable = owner && body.period !== "past";
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <PageHead title="Mục tiêu & KPI" intro="Mục tiêu tháng của công ty, chia cho từng phòng và từng người, so với số thực tế." />
      <Notice ok={ok} error={error} />
      <p><Link href={`/goals?month=${shiftMonth(m, -1)}`}>‹ Tháng trước</Link> · <strong>Tháng {m.slice(5)}/{m.slice(0, 4)}</strong>{body.period ? ` (${PERIOD[body.period] || ""})` : ""} · <Link href={`/goals?month=${shiftMonth(m, 1)}`}>Tháng sau ›</Link></p>
      {data.status === 403 ? <p role="alert">Chỉ admin/owner xem được trang này.</p> : null}
      {data.status === 422 ? <p role="alert">Tháng này nằm ngoài khoảng xem được (24 tháng trước đến 12 tháng tới).</p> : null}
      {data.status !== 200 && data.status !== 403 && data.status !== 422 ? <p role="alert">Không tải được (mã {data.status}).</p> : null}
      {data.status === 200 ? (
        <>
          <p><small>Chủ đặt mục tiêu tháng. CEO chia thành chỉ tiêu từng phòng theo công thức cố định (dựa trên 3 tháng trước); chỉ tiêu chủ tự đặt không bị ghi đè. Số thực tế do hệ thống tính từ dữ liệu, không qua AI.
            {body.period === "current" ? ` Đã qua ${Number(body.days_elapsed) || 0}/${Number(body.days_in_month) || 0} ngày; dự phóng = lũy kế chia đều cho cả tháng.` : ""}</small></p>

          <section>
            <h2>Mục tiêu tháng của chủ</h2>
            <table>
              <thead><tr><th>Mục tiêu</th><th className="num">Mức</th><th>Ghi chú</th>{writable ? <th>Đặt lại</th> : null}</tr></thead>
              <tbody>
                {goals.map((g) => (
                  <tr key={g.key}>
                    <td>{text(g.title)}</td>
                    <td className="num">{vnd(g.target_minor)}</td>
                    <td>{text(g.note || "")}</td>
                    {writable ? (
                      <td>
                        <form method="post" action="/actions/goals">
                          <Hidden m={m} op="goal" /><input type="hidden" name="key" value={g.key} />
                          <input name="target_minor" inputMode="numeric" required size={14} placeholder="VD 500.000.000" aria-label={`Mức ${text(g.title)} (đồng)`} />{" "}
                          <input name="note" maxLength={300} size={18} placeholder="Ghi chú" aria-label="Ghi chú" />{" "}
                          <button type="submit">Lưu</button>
                        </form>
                      </td>
                    ) : null}
                  </tr>
                ))}
              </tbody>
            </table>
            {writable ? (
              <form method="post" action="/actions/goals">
                <Hidden m={m} op="split" />
                <button type="submit">CEO chia mục tiêu thành chỉ tiêu phòng</button>{" "}
                <small>Chạy lại được bất cứ lúc nào sau khi đổi mục tiêu. Chỉ tiêu phòng Bán hàng được chia tiếp cho từng người của phòng (xem và sửa ở trang <Link href="/staff">Nhân viên</Link>).</small>
              </form>
            ) : null}
            {!owner ? <p><small>Chỉ chủ (owner) đặt mục tiêu và chỉ tiêu.</small></p> : null}
          </section>

          <section>
            <h2>KPI từng phòng</h2>
            {departments.map((d) => (
              <section key={d}>
                <h3>{text(names[d] || d)}</h3>
                <table>
                  <thead><tr><th>KPI</th><th className="num">Thực tế</th><th className="num">Dự phóng</th><th className="num">Chỉ tiêu</th><th>Trạng thái</th>{writable ? <th>Chủ đặt chỉ tiêu</th> : null}</tr></thead>
                  <tbody>
                    {items.filter((k) => k.department === d).map((k) => (
                      <tr key={k.key}>
                        <td>{text(k.title)}{k.note ? <><br /><small>{text(k.note)}</small></> : null}<br /><small>{k.better === "lower" ? "Càng thấp càng tốt" : "Càng cao càng tốt"}</small></td>
                        <td className="num">{figure(k.unit, k.actual)}</td>
                        <td className="num">{figure(k.unit, k.projected)}</td>
                        <td className="num">{figure(k.unit, k.target)}{k.target_source ? <><br /><small>{SOURCE[k.target_source] || ""}</small></> : null}</td>
                        <td>{k.status === "behind" ? <strong>{STATUS.behind}</strong> : STATUS[k.status] || ""}{Number.isInteger(k.percent) ? ` (${k.percent}%)` : ""}</td>
                        {writable ? (
                          <td>
                            <form method="post" action="/actions/goals">
                              <Hidden m={m} op="target" /><input type="hidden" name="key" value={k.key} />
                              <input name="target" inputMode="numeric" required size={12} aria-label={`Chỉ tiêu ${text(k.title)}`} />{" "}
                              <button type="submit" className="btn-quiet">Đặt</button>
                            </form>
                          </td>
                        ) : null}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </section>
            ))}
            {missing.length ? (
              <>
                <h2>Phòng chưa đo được</h2>
                <ul>{missing.map((x) => <li key={String(x.department)}>{text(names[x.department] || x.department)}: {text(x.reason)}</li>)}</ul>
              </>
            ) : null}
          </section>
        </>
      ) : null}
    </main>
  );
}

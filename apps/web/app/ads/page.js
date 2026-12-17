import { isUuid } from "../lib/api.mjs";
import { STATUSES } from "../lib/ads.mjs";
import { Nav, Notice } from "../lib/messages.js";
import { PageHead } from "../lib/PageParts.js";
import { money } from "../lib/quote.mjs";
import { text } from "../lib/report.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

function list(value) {
  return Array.isArray(value) ? value.filter((v) => typeof v === "string") : [];
}

function n(value) {
  return Number(value) || 0;
}

function thisMonday() {
  const vn = new Date(Date.now() + 7 * 3600 * 1000);
  const day = (vn.getUTCDay() + 6) % 7;
  vn.setUTCDate(vn.getUTCDate() - day);
  return vn.toISOString().slice(0, 10);
}

// ONE-102: ONE drafts a Google Ads search campaign, the owner approves the spend, a person creates it in Google Ads
// and types in the weekly spend. ONE never calls Google and never spends.
export default async function Ads({ searchParams }) {
  const { ok, error } = await searchParams;
  const me = await load("/me");
  const data = await load("/org/ad-plans");
  const body = data.status === 200 && data.body && typeof data.body === "object" ? data.body : null;
  const draft = body ? await load("/org/ad-plans/suggest") : null;
  const d = draft?.status === 200 && draft.body && typeof draft.body === "object" ? draft.body : {};
  const owner = me.body?.role === "owner";
  const plans = Array.isArray(body?.plans) ? body.plans.filter((p) => isUuid(p?.id)) : [];
  const report = Array.isArray(body?.report) ? body.report : [];
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <PageHead title="Quảng cáo Google" intro="ONE soạn chiến dịch, chủ duyệt mức chi, người chạy tay trên Google Ads; ONE không tự chi tiền." />
      <Notice ok={ok} error={error} />
      {data.status === 403 ? <p role="alert">Chỉ admin/owner xem được trang này.</p> : null}
      {data.status !== 200 && data.status !== 403 ? <p role="alert">Không tải được (mã {data.status}).</p> : null}
      {body ? (
        <>
          <p>ONE soạn kế hoạch quảng cáo tìm kiếm từ hàng bán chạy và khu vực. <strong>Chỉ chủ (owner) duyệt chi.</strong> Sau khi duyệt, anh/chị tạo chiến dịch trên Google Ads đúng ngân sách đã duyệt, bấm Đang chạy, rồi nhập chi phí mỗi tuần. ONE không kết nối Google Ads và không tự chi tiền.</p>
          <section>
            <h2>Chi phí và khách mới từ Google Ads</h2>
            <table>
              <thead><tr><th>Tháng</th><th>Chi phí</th><th>Lượt nhấp</th><th>Khách mới có đơn</th><th>Chi phí/khách mới</th></tr></thead>
              <tbody>{report.map((r) => <tr key={text(r.month)}><td>{text(r.month)}</td><td>{money(r.spend_minor)}</td><td>{n(r.clicks)}</td><td>{n(r.new_customers)}</td><td>{r.cost_per_new_customer_minor == null ? "—" : money(r.cost_per_new_customer_minor)}</td></tr>)}</tbody>
            </table>
            <p><small>Khách mới = khách hỏi ghi nguồn Quảng cáo Google đã có đơn đầu (mỗi khách tính một lần). Nhân viên cần chọn đúng nguồn khi ghi khách hỏi.</small></p>
            <details>
              <summary className="btn">Tạo kế hoạch mới (ONE đã soạn sẵn)</summary>
              <form method="post" action="/actions/ads" className="my-act">
                <input type="hidden" name="op" value="create" />
                <label>Tên <input name="name" required maxLength={100} defaultValue={text(d.name)} /></label>
                <label>Khu vực <input name="area" maxLength={100} defaultValue={text(d.area)} /></label>
                <label>Từ khóa, mỗi dòng một (tối đa 30, mỗi dòng ≤ 80 ký tự)<br /><textarea name="keywords" required rows={6} cols={60} defaultValue={list(d.keywords).join("\n")} /></label>
                <label>Tiêu đề, mỗi dòng một (3–15, mỗi dòng ≤ 30 ký tự)<br /><textarea name="headlines" required rows={5} cols={60} defaultValue={list(d.headlines).join("\n")} /></label>
                <label>Mô tả, mỗi dòng một (2–4, mỗi dòng ≤ 90 ký tự)<br /><textarea name="descriptions" required rows={3} cols={90} defaultValue={list(d.descriptions).join("\n")} /></label>
                <label>Trang đích (https) <input name="landing_url" type="url" required maxLength={300} size={50} /></label>
                <label>Ngân sách mỗi ngày (đ) <input name="daily_budget" required inputMode="numeric" defaultValue={n(d.daily_budget_minor) || 100000} /></label>
                <label>Số ngày (1–90) <input name="days" required inputMode="numeric" defaultValue={n(d.days) || 30} /></label>
                <button type="submit" className="btn">Gửi chủ duyệt chi</button>
              </form>
            </details>
          </section>
          <section>
            <h2>Kế hoạch</h2>
            {plans.length === 0 ? <p className="empty">Chưa có kế hoạch nào.</p> : (
              <ul className="rows">
                {plans.map((p) => (
                  <li key={p.id} className="row">
                    <div className="row-text">
                      <span className="row-title">{text(p.name)} · {STATUSES[p.status] || text(p.status)}</span>
                      <span className="row-meta">Ngân sách {money(p.daily_budget_minor)}/ngày × {n(p.days)} ngày = tối đa <strong>{money(n(p.daily_budget_minor) * n(p.days))}</strong>{p.area ? ` · ${text(p.area)}` : ""}</span>
                      <span className="row-meta">Đã chi {money(p.spent_minor)} · {n(p.clicks)} lượt nhấp{p.over_cap ? <strong> · VƯỢT ngân sách đã duyệt</strong> : null}</span>
                      <span className="row-meta">Từ khóa: {list(p.keywords).map(text).join(", ")}</span>
                      <span className="row-meta">Tiêu đề: {list(p.headlines).map(text).join(" | ")}</span>
                      <span className="row-meta">Mô tả: {list(p.descriptions).map(text).join(" | ")} · Trang đích: <code>{text(p.landing_url)}</code></span>
                      {p.decision_note ? <span className="row-meta">Ghi chú của chủ: {text(p.decision_note)}</span> : null}
                    </div>
                    <div className="my-actions">
                      {p.status === "draft" && owner ? (
                        <>
                          <form method="post" action="/actions/ads"><input type="hidden" name="op" value="decide" /><input type="hidden" name="plan_id" value={p.id} /><input type="hidden" name="decision" value="approve" /><button type="submit" className="btn">Duyệt chi tối đa {money(n(p.daily_budget_minor) * n(p.days))}</button></form>
                          <details><summary className="btn btn-quiet">Không duyệt</summary>
                            <form method="post" action="/actions/ads" className="my-act"><input type="hidden" name="op" value="decide" /><input type="hidden" name="plan_id" value={p.id} /><input type="hidden" name="decision" value="reject" /><label>Lý do <input name="note" required maxLength={300} /></label><button type="submit" className="btn btn-quiet">Ghi</button></form>
                          </details>
                        </>
                      ) : null}
                      {p.status === "draft" && !owner ? <span className="row-meta">Chờ chủ duyệt</span> : null}
                      {p.status === "approved" ? <form method="post" action="/actions/ads"><input type="hidden" name="op" value="status" /><input type="hidden" name="plan_id" value={p.id} /><input type="hidden" name="status" value="running" /><button type="submit" className="btn">Đã tạo trên Google Ads, đang chạy</button></form> : null}
                      {p.status === "approved" || p.status === "running" ? <form method="post" action="/actions/ads"><input type="hidden" name="op" value="status" /><input type="hidden" name="plan_id" value={p.id} /><input type="hidden" name="status" value="stopped" /><button type="submit" className="btn btn-quiet">Dừng</button></form> : null}
                      {p.status === "running" || p.status === "stopped" ? (
                        <details><summary className="btn btn-quiet">Nhập chi phí tuần</summary>
                          <form method="post" action="/actions/ads" className="my-act"><input type="hidden" name="op" value="spend" /><input type="hidden" name="plan_id" value={p.id} />
                            <label>Tuần bắt đầu (thứ Hai) <input name="week_start" type="date" required defaultValue={thisMonday()} /></label>
                            <label>Chi phí (đ) <input name="spend" required inputMode="numeric" /></label>
                            <label>Lượt nhấp <input name="clicks" inputMode="numeric" /></label>
                            <button type="submit" className="btn">Lưu</button></form>
                        </details>
                      ) : null}
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </section>
        </>
      ) : null}
    </main>
  );
}

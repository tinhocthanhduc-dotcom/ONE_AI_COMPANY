import { isUuid } from "../lib/api.mjs";
import { SOURCES, STAGES } from "../lib/leads.mjs";
import { Nav, Notice } from "../lib/messages.js";
import { PageHead } from "../lib/PageParts.js";
import { text } from "../lib/report.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

function vn(value) {
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? "" : d.toLocaleString("vi-VN", { timeZone: "Asia/Ho_Chi_Minh", dateStyle: "short", timeStyle: "short" });
}

function Op({ op, id, label, children }) {
  return (
    <form method="post" action="/actions/one-leads" style={{ display: "inline" }}>
      <input type="hidden" name="op" value={op} />
      <input type="hidden" name="lead_id" value={id} />
      {children} <button type="submit">{label}</button>
    </form>
  );
}

const NEXT = { new: "contacted", contacted: "qualified", qualified: "proposal", proposal: "won" };

// ONE-057: ONE's own sales funnel (ONE organization only). Nothing on this page sends anything.
export default async function OneLeads({ searchParams }) {
  const { ok, error } = await searchParams;
  const me = await load("/me");
  const data = await load("/org/one-leads");
  const owner = me.body?.role === "owner";
  const body = data.status === 200 && data.body && typeof data.body === "object" ? data.body : null;
  const stages = body?.funnel?.stages || {};
  const recent = body?.funnel?.recent || {};
  const leads = Array.isArray(body?.leads) ? body.leads.filter((l) => isUuid(l?.id)).slice(0, 500) : [];
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} />
      {data.status === 404 ? <p>Không tìm thấy trang.</p> : null}
      {data.status === 403 ? <p role="alert">Chỉ admin/owner xem được trang này.</p> : null}
      {data.status !== 200 && data.status !== 403 && data.status !== 404 ? <p role="alert">Không tải được (mã {data.status}).</p> : null}
      {body ? (
        <>
          <PageHead title="Khách tiềm năng ONE" intro="Doanh nghiệp quan tâm tới ONE và giai đoạn bán hàng." />
          <Notice ok={ok} error={error} />
          <p>{Object.entries(STAGES).map(([k, v]) => `${v}: ${Number(stages[k]) || 0}`).join(" · ")}</p>
          <p>{Number(recent.days) || 90} ngày qua: nhận {Number(recent.received) || 0} (từ form {Number(recent.from_form) || 0}), chốt {Number(recent.won) || 0}, không thành {Number(recent.lost) || 0}{Number.isInteger(recent.win_rate_percent) ? `, tỉ lệ chốt ${recent.win_rate_percent}%` : ""} · cần liên hệ lại hôm nay {Number(recent.follow_ups_due) || 0} · mới quá 24 giờ chưa liên hệ {Number(recent.new_over_24h) || 0}</p>
          <p><small>Form công khai: <code>/public/one/contact</code> trên địa chỉ API (cần mở đường này qua Cloudflare Tunnel). Form chỉ mở khi đã đặt ONE_PRIVACY_CONTACT và ONE_LEAD_RETENTION_MONTHS (thông báo xử lý dữ liệu). Thông tin liên hệ chỉ admin/owner thấy, không gửi cho AI. Khách yêu cầu xóa: owner bấm Xóa dữ liệu cá nhân. Gói và giá bán ONE chưa chốt: trang này chỉ theo dõi phễu.</small></p>
          <section>
            <h2>Thêm khách tiềm năng</h2>
            <form method="post" action="/actions/one-leads">
              <input type="hidden" name="op" value="lead" />
              <p><label>Tên doanh nghiệp <input name="business_name" required maxLength={200} /></label>{" "}
                <label>Người liên hệ <input name="contact_name" maxLength={100} /></label>{" "}
                <label>Email/SĐT di động <input name="contact" required maxLength={254} /></label></p>
              <p><label>Nguồn <select name="source" required>{Object.entries(SOURCES).filter(([k]) => k !== "website_form").map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>{" "}
                <label>Ngành <input name="industry" maxLength={100} /></label>{" "}
                <label>Liên hệ lại ngày <input type="date" name="next_action_on" /></label></p>
              <p><label>Nhu cầu<br /><textarea name="need" maxLength={1000} rows={3} cols={70} /></label></p>
              <button type="submit">Thêm</button>
            </form>
          </section>
          <section>
            <h2>Danh sách</h2>
            {leads.length === 0 ? <p>Chưa có khách tiềm năng.</p> : (
              <table>
                <thead><tr><th>Nhận lúc</th><th>Doanh nghiệp</th><th>Liên hệ</th><th>Nguồn · nhu cầu</th><th>Giai đoạn</th><th>Liên hệ lại</th><th></th></tr></thead>
                <tbody>
                  {leads.map((l) => {
                    const open = !["won", "lost"].includes(l.stage);
                    const next = NEXT[l.stage];
                    return (
                      <tr key={l.id}>
                        <td>{vn(l.received_at)}</td>
                        <td>{text(l.business_name)}{l.industry ? <><br /><small>{text(l.industry)}</small></> : null}</td>
                        <td>{text(l.contact_name)}<br /><small>{text(l.contact)}</small>{l.marketing_opt_in ? <><br /><small>{l.consent_id ? "Đã ghi sổ đồng ý" : "Đồng ý nhận tin (chưa ghi sổ)"}</small></> : null}</td>
                        <td>{SOURCES[l.source] || text(l.source)}<br /><small>{text(l.need)}</small></td>
                        <td>{STAGES[l.stage] || text(l.stage)}{l.lost_reason ? <><br /><small>{text(l.lost_reason)}</small></> : null}</td>
                        <td>{text(l.next_action_on) || "—"}{l.note ? <><br /><small>{text(l.note)}</small></> : null}</td>
                        <td>
                          {open && next && next !== "won" ? <Op op="stage" id={l.id} label={`→ ${STAGES[next]}`}><input type="hidden" name="stage" value={next} /></Op> : null}
                          {open ? <Op op="stage" id={l.id} label="Đã chốt"><input type="hidden" name="stage" value="won" />{owner ? <input name="ledger_customer_id" placeholder="ID khách trong sổ cái (tùy chọn)" maxLength={36} /> : null}</Op> : null}
                          {open ? <Op op="stage" id={l.id} label="Không thành"><input type="hidden" name="stage" value="lost" /><input name="lost_reason" required maxLength={300} placeholder="Lý do" /></Op> : null}
                          {open && !l.erased_at ? <Op op="follow" id={l.id} label="Lưu"><input type="date" name="next_action_on" aria-label="Liên hệ lại ngày" /><input name="note" maxLength={1000} placeholder="Ghi chú" /></Op> : null}
                          {l.marketing_opt_in && !l.consent_id && l.source === "website_form" && !l.erased_at ? <Op op="consent" id={l.id} label="Ghi vào sổ đồng ý" /> : null}
                          {owner && !l.erased_at ? <Op op="erase" id={l.id} label="Xóa dữ liệu cá nhân (theo yêu cầu)"><label><input type="checkbox" name="confirm" value="1" required /> xác nhận (không hoàn tác)</label></Op> : null}
                          {l.erased_at ? <small>Đã xóa dữ liệu cá nhân {vn(l.erased_at)}{l.consent_id ? " · xóa tiếp dòng trong Sổ đồng ý" : ""}</small> : null}
                          {l.form_version ? <><br /><small>Form {text(l.form_version)}</small></> : null}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            )}
          </section>
        </>
      ) : null}
    </main>
  );
}

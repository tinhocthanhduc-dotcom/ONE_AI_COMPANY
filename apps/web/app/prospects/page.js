import { isUuid } from "../lib/api.mjs";
import { LIST_KINDS, STATUSES } from "../lib/prospects.mjs";
import { ResultForms } from "../lib/prospectviews.js";
import { Nav, Notice } from "../lib/messages.js";
import { PageHead } from "../lib/PageParts.js";
import { text } from "../lib/report.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

// ONE-100: businesses around the shop (new registrations, Google Maps lists) to call or visit, a few a day by
// district. An interested business becomes an inquiry. Nothing here calls anyone or sends anything.
export default async function Prospects({ searchParams }) {
  const { ok, error } = await searchParams;
  const me = await load("/me");
  const data = await load("/org/prospects");
  const body = data.status === 200 && data.body && typeof data.body === "object" ? data.body : null;
  const counts = body?.counts || {};
  const districts = Array.isArray(body?.waiting_by_district) ? body.waiting_by_district : [];
  const rows = Array.isArray(body?.prospects) ? body.prospects.filter((p) => isUuid(p?.id)) : [];
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <PageHead title="Tìm khách quanh đây" intro="Doanh nghiệp quanh khu vực để nhân viên gọi hoặc ghé chào; mỗi nơi thành một Việc." />
      <Notice ok={ok} error={error} />
      {data.status === 403 ? <p role="alert">Chỉ admin/owner xem được trang này.</p> : null}
      {data.status !== 200 && data.status !== 403 ? <p role="alert">Không tải được (mã {data.status}).</p> : null}
      {body ? (
        <>
          <p>Dán danh sách doanh nghiệp (DN mới thành lập, danh sách từ Google Maps...). Mỗi ngày hệ thống giao tối đa <strong>{Number(body.per_day) || 10}</strong> Việc Gọi/ghé cho nhân viên bán hàng, gom theo quận để ghé một lượt. Doanh nghiệp đã là khách (trùng SĐT/MST trong phần mềm bán hàng) được bỏ qua. Doanh nghiệp quan tâm thành khách hỏi.</p>
          <p>{Object.entries(STATUSES).map(([k, v]) => `${v}: ${Number(counts[k]) || 0}`).join(" · ")}</p>
          {districts.length ? <p>Đang chờ theo quận: {districts.map((d) => `${text(d.district) || "(chưa ghi quận)"} ${Number(d.waiting) || 0}`).join(" · ")}</p> : null}
          <details>
            <summary className="btn">Dán danh sách</summary>
            <form method="post" action="/actions/prospects" className="my-act">
              <input type="hidden" name="op" value="import" />
              <label>Loại danh sách <select name="list_kind" required>{Object.entries(LIST_KINDS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>
              <label>Tên danh sách (VD DN mới Q1 tháng 12) <input name="list_name" maxLength={100} /></label>
              <label>Copy từ Excel, mỗi dòng một DN, các cột theo thứ tự: Tên · SĐT · MST · Địa chỉ · Quận · Ngành · Ngày thành lập (dd/mm/yyyy). Tối đa 500 dòng.<br />
                <textarea name="rows" required rows={8} cols={90} /></label>
              <button type="submit" className="btn">Thêm vào danh sách</button>
            </form>
          </details>
          <section>
            <h2>Danh sách</h2>
            {rows.length === 0 ? <p className="empty">Chưa có doanh nghiệp nào.</p> : (
              <table>
                <thead><tr><th>Doanh nghiệp</th><th>Liên hệ</th><th>Khu vực</th><th>Nguồn</th><th>Trạng thái</th><th></th></tr></thead>
                <tbody>
                  {rows.map((p) => (
                    <tr key={p.id}>
                      <td>{text(p.name)}{p.industry ? <><br /><small>{text(p.industry)}</small></> : null}</td>
                      <td>{text(p.phone) || "—"}{p.tax_code ? <><br /><small>MST {text(p.tax_code)}</small></> : null}</td>
                      <td>{text(p.district)}<br /><small>{text(p.address)}</small></td>
                      <td>{LIST_KINDS[p.list_kind] || ""}{p.list_name ? <><br /><small>{text(p.list_name)}</small></> : null}{p.registered_on ? <><br /><small>Thành lập {text(p.registered_on)}</small></> : null}</td>
                      <td>{STATUSES[p.status] || text(p.status)}{p.status_note ? <><br /><small>{text(p.status_note)}</small></> : null}</td>
                      <td>{["new", "contacting", "unreachable"].includes(p.status) ? <ResultForms id={p.id} back="/prospects" /> : null}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            <p><small>SĐT, MST chỉ admin/owner và người được giao Việc thấy, không gửi cho AI. ONE không tự gọi hay nhắn cho doanh nghiệp nào.</small></p>
          </section>
        </>
      ) : null}
    </main>
  );
}

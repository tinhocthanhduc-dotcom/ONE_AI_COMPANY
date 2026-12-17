import { isUuid } from "../lib/api.mjs";
import { MAX_EXPORT, VAT_RATES } from "../lib/einvoice.mjs";
import { vnToday } from "../lib/forms.mjs";
import { Nav, Notice } from "../lib/messages.js";
import { PageHead } from "../lib/PageParts.js";
import { formatVnd, text } from "../lib/report.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

function list(value, max = 500) {
  return Array.isArray(value) ? value.filter((r) => r && typeof r === "object").slice(0, max) : [];
}

function Op({ op, children, label }) {
  return (
    <form method="post" action="/actions/einvoice" style={{ display: "inline" }}>
      <input type="hidden" name="op" value={op} />
      {children} <button type="submit">{label}</button>
    </form>
  );
}

// ONE-058: e-invoice drafts of ONE's own invoices (level C). ONE prepares the file; the owner issues the
// e-invoice in their software. Nothing on this page sends or issues anything.
export default async function Einvoice({ searchParams }) {
  const { ok, error } = await searchParams;
  const me = await load("/me");
  const data = await load("/org/ledger/einvoice");
  const owner = me.body?.role === "owner";
  const body = data.status === 200 && data.body && typeof data.body === "object" ? data.body : null;
  const pending = list(body?.pending).filter((p) => isUuid(p.id));
  const buyers = list(body?.buyers).filter((b) => isUuid(b.id));
  const refs = list(body?.refs);
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      {data.status === 404 ? <p>Không tìm thấy trang.</p> : null}
      {data.status === 403 ? <p role="alert">Chỉ admin/owner xem được trang này.</p> : null}
      {data.status !== 200 && data.status !== 403 && data.status !== 404 ? <p role="alert">Không tải được (mã {data.status}).</p> : null}
      {body ? (
        <>
          <PageHead title="Hóa đơn điện tử" />
          <Notice ok={ok} error={error} />
          <p>ONE soạn file Excel từ hóa đơn trong Sổ cái ONE để nhập vào phần mềm hóa đơn điện tử (MISA, Viettel...). <strong>ONE không phát hành và không gửi gì cho cơ quan thuế</strong>: anh/chị kiểm tra, ký phát hành trong phần mềm, rồi ghi lại ký hiệu-số ở đây để không xuất trùng.</p>
          <section>
            <h2>Hóa đơn chưa có hóa đơn điện tử</h2>
            {pending.length === 0 ? <p>Không có hóa đơn nào cần xuất.</p> : (
              <form method="post" action="/downloads/einvoice">
                <table>
                  <thead><tr><th></th><th>Số ONE</th><th>Ngày</th><th>Khách</th><th>MST</th><th>Nội dung</th><th>Số tiền</th><th>Trạng thái</th><th>Cần bổ sung</th></tr></thead>
                  <tbody>
                    {pending.slice(0, MAX_EXPORT).map((p) => (
                      <tr key={p.id}>
                        <td>{owner ? <input type="checkbox" name="invoice_id" value={p.id} aria-label={`Chọn ${text(p.number)}`} /> : null}</td>
                        <td>{text(p.number)}</td><td>{text(p.issue_date)}</td><td>{text(p.name)}</td><td>{text(p.tax_code)}</td>
                        <td>{text(p.description)}</td><td>{formatVnd(p.amount_minor)}</td><td>{p.status === "issued" ? "Đã phát hành (sổ ONE)" : "Nháp"}</td>
                        <td>{list(p.missing, 5).map(text).join(", ")}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                {owner ? (
                  <p>
                    <label>Thuế suất GTGT <select name="vat_rate" required defaultValue=""><option value="" disabled>Chọn thuế suất</option>{Object.entries(VAT_RATES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>{" "}
                    Số tiền trong sổ: <label><input type="radio" name="amount_includes_vat" value="yes" required /> đã gồm thuế</label>{" "}
                    <label><input type="radio" name="amount_includes_vat" value="no" /> chưa gồm thuế</label>{" "}
                    <button type="submit">Tải file Excel nháp</button>
                    <br /><small>Thuế suất do anh/chị chọn theo dịch vụ và quy định giảm thuế đang áp dụng; ONE không tự chọn.</small>
                  </p>
                ) : <p><small>Chỉ owner xuất file.</small></p>}
              </form>
            )}
            {owner && pending.length > 0 ? (
              <>
                <h2>Ghi số hóa đơn điện tử đã phát hành</h2>
                <Op op="ref" label="Ghi lại">
                  <select name="invoice_id" required aria-label="Hóa đơn ONE">{pending.map((p) => <option key={p.id} value={p.id}>{text(p.number)}</option>)}</select>{" "}
                  <input name="ref" required maxLength={60} pattern="[A-Za-z0-9][A-Za-z0-9/._\-]{0,59}" placeholder="Ký hiệu-số, vd 1C26TAA-0000123" aria-label="Ký hiệu-số" />{" "}
                  <input type="date" name="issued_on" required defaultValue={vnToday()} aria-label="Ngày phát hành" />
                </Op>
                <p><small>Mỗi hóa đơn ONE ghi được một lần. Ghi nhầm: hủy hóa đơn ONE trong Sổ cái và lập lại.</small></p>
              </>
            ) : null}
          </section>
          <section>
            <h2>Thông tin người mua</h2>
            {buyers.length === 0 ? <p>Chưa có khách trong Sổ cái ONE.</p> : (
              <table>
                <thead><tr><th>Khách</th><th>Tên pháp lý</th><th>MST</th><th>Địa chỉ</th><th>Email nhận hóa đơn</th>{owner ? <th></th> : null}</tr></thead>
                <tbody>
                  {buyers.map((b) => (
                    <tr key={b.id}>
                      <td>{text(b.name)}</td>
                      {owner ? (
                        <td colSpan={5}>
                          <Op op="buyer" label="Lưu">
                            <input type="hidden" name="customer_id" value={b.id} />
                            <input name="legal_name" maxLength={400} defaultValue={text(b.legal_name)} placeholder="Tên pháp lý" aria-label="Tên pháp lý" />{" "}
                            <input name="tax_code" maxLength={14} pattern="[0-9]{10}(-[0-9]{3})?" defaultValue={text(b.tax_code)} placeholder="MST" aria-label="Mã số thuế" />{" "}
                            <input name="address" maxLength={400} defaultValue={text(b.address)} placeholder="Địa chỉ" aria-label="Địa chỉ" />{" "}
                            <input name="invoice_email" type="email" maxLength={254} defaultValue={text(b.invoice_email)} placeholder="Email nhận hóa đơn" aria-label="Email nhận hóa đơn" />
                          </Op>
                        </td>
                      ) : (
                        <><td>{text(b.legal_name)}</td><td>{text(b.tax_code)}</td><td>{text(b.address)}</td><td>{text(b.invoice_email)}</td></>
                      )}
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </section>
          <section>
            <h2>Đã ghi số hóa đơn điện tử</h2>
            {refs.length === 0 ? <p>Chưa có.</p> : (
              <table>
                <thead><tr><th>Số ONE</th><th>Ký hiệu-số</th><th>Ngày phát hành</th></tr></thead>
                <tbody>{refs.map((r, i) => <tr key={i}><td>{text(r.number)}</td><td>{text(r.ref)}</td><td>{text(r.issued_on)}</td></tr>)}</tbody>
              </table>
            )}
          </section>
        </>
      ) : null}
    </main>
  );
}

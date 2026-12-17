import { Nav, Notice } from "../lib/messages.js";
import { PageHead } from "../lib/PageParts.js";
import { SOURCES } from "../lib/consents.mjs";
import { vnToday } from "../lib/forms.mjs";
import { number, text } from "../lib/report.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

// ONE-052: consent register (ADR-0006 D6). Admin/owner. Addresses are shown masked; the full address is
// sealed and never comes back to the web. Nothing on this page sends a message.
const STATUS = { granted: "Đồng ý", withdrawn: "Đã rút", bounced: "Thư bị trả về", complained: "Báo spam" };
const VIA = { owner: "do cửa hàng ghi", link: "qua liên kết hủy nhận", provider: "do nhà cung cấp gửi thư báo" };
const CHANNEL = { email: "Email", phone: "SĐT" };

function Form({ op, label, children }) {
  return (
    <form method="post" action="/actions/consents">
      <input type="hidden" name="op" value={op} />
      {children} <button type="submit">{label}</button>
    </form>
  );
}

function Common() {
  return (
    <>
      <select name="channel" aria-label="Kênh">{Object.entries(CHANNEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select>{" "}
      <select name="source" aria-label="Cách đồng ý">{Object.entries(SOURCES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select>{" "}
      <label>Ngày đồng ý <input type="date" name="consent_on" required defaultValue={vnToday()} max={vnToday()} /></label>{" "}
      <input name="evidence" required maxLength={500} placeholder="Bằng chứng, không ghi tên/SĐT (VD: phiếu đăng ký số 15)" aria-label="Bằng chứng" size={50} />
    </>
  );
}

export default async function Consents({ searchParams }) {
  const { ok, error } = await searchParams;
  const me = await load("/me");
  const role = me.body?.role;
  const ledger = me.body?.ledger === true;
  if (role !== "admin" && role !== "owner") {
    return (<main><Nav role={role} ledger={ledger} sales={me.body?.sales_model} /><h1>Sổ đồng ý nhận tin</h1><p role="alert">Chỉ admin và owner xem được sổ đồng ý.</p></main>);
  }
  const r = await load("/org/consents");
  const data = r.status === 200 && r.body && typeof r.body === "object" ? r.body : null;
  const items = Array.isArray(data?.items) ? data.items.slice(0, 500) : [];
  const counts = data?.counts || {};
  const owner = role === "owner";
  return (
    <main>
      <Nav role={role} ledger={ledger} sales={me.body?.sales_model} />
      <PageHead title="Sổ đồng ý nhận tin" intro="Ai đã đồng ý nhận tin qua kênh nào; ONE chỉ gửi cho người có tên trong sổ." />
      <p>Chỉ ghi khách <strong>đã đồng ý rõ ràng</strong> nhận tin tiếp thị, kèm cách đồng ý và bằng chứng (Luật Bảo vệ dữ liệu cá nhân 91/2025). Không nhập danh sách mua hoặc thu thập không có đồng ý. Địa chỉ được mã hóa; trang này chỉ hiện dạng che. Khách rút đồng ý (qua liên kết hủy nhận hoặc báo cửa hàng) sẽ không bao giờ nằm trong lô gửi.</p>
      <Notice ok={ok} error={error} />
      {r.status === 503 ? <p role="alert">Sổ đồng ý chưa được bật trên máy chủ (thiếu khóa).</p> : null}
      <p>Đang đồng ý: {number(counts.granted) ?? 0} · Đã rút: {number(counts.withdrawn) ?? 0} · Thư bị trả về: {number(counts.bounced) ?? 0} · Báo spam: {number(counts.complained) ?? 0}</p>

      <section>
        <h2>Thêm một người</h2>
        <Form op="add" label="Ghi đồng ý">
          <input name="address" required maxLength={254} placeholder="Email hoặc số điện thoại" aria-label="Địa chỉ" />{" "}
          <input name="label" maxLength={200} placeholder="Tên (tùy chọn)" aria-label="Tên" />{" "}
          <Common />
        </Form>
      </section>

      <section>
        <h2>Nhập nhiều người cùng một cách đồng ý</h2>
        <Form op="import" label="Nhập danh sách">
          <textarea name="rows" required rows={6} cols={60} placeholder={"mỗi dòng: địa chỉ, tên\nan@example.com, Anh An"} aria-label="Danh sách" /><br />
          <Common />
        </Form>
        <p><small>Tối đa 500 dòng mỗi lần. Dòng trùng (kể cả người đã rút) hoặc sai định dạng bị bỏ qua.</small></p>
      </section>

      <section>
        <h2>Danh sách</h2>
        {data === null && r.status !== 503 ? <p role="alert">Không tải được sổ đồng ý (mã {r.status}).</p> : null}
        {items.length === 0 ? <p>Chưa có ai trong sổ.</p> : (
          <table>
            <thead><tr><th>Kênh</th><th>Địa chỉ</th><th>Tên</th><th>Cách đồng ý</th><th>Ngày</th><th>Bằng chứng</th><th>Trạng thái</th><th>Thao tác</th></tr></thead>
            <tbody>{items.map((c) => (
              <tr key={text(c.id)}>
                <td>{CHANNEL[c.channel] || text(c.channel)}</td>
                <td>{c.erased_at ? <em>đã xóa</em> : text(c.address_hint)}</td><td>{text(c.label)}</td>
                <td>{SOURCES[c.source] || text(c.source)}</td><td>{text(c.consent_at).slice(0, 10)}</td><td>{text(c.evidence)}</td>
                <td>{STATUS[c.status] || text(c.status)}{c.status_via ? <><br /><small>{VIA[c.status_via] || text(c.status_via)}</small></> : null}</td>
                <td>
                  {c.status === "granted" ? <Form op="withdraw" label="Rút đồng ý"><input type="hidden" name="id" value={text(c.id)} /></Form> : null}
                  {owner && !c.erased_at ? (
                    <Form op="erase" label="Xóa dữ liệu">
                      <input type="hidden" name="id" value={text(c.id)} />
                      <input name="confirm" required pattern="XOA" placeholder="Gõ XOA" aria-label="Xác nhận xóa" size={6} />
                    </Form>
                  ) : null}
                </td>
              </tr>
            ))}</tbody>
          </table>
        )}
        <p><small>Rút đồng ý là vĩnh viễn. «Xóa dữ liệu» (chỉ owner, khi khách yêu cầu) xóa địa chỉ và tên, chỉ giữ dấu mã hóa để không liên hệ lại; lịch sử đồng ý được giữ làm bằng chứng.</small></p>
      </section>
    </main>
  );
}

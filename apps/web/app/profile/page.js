import { text } from "../lib/report.mjs";
import { Nav, Notice } from "../lib/messages.js";
import { PageHead } from "../lib/PageParts.js";
import { PROFILE_FIELDS, SALES_MODELS } from "../lib/forms.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

export default async function Profile({ searchParams }) {
  const { ok, error } = await searchParams;
  const me = await load("/me");
  const profile = await load("/org/business-profile/current");
  const doc = profile.status === 200 && profile.body?.document && typeof profile.body.document === "object" ? profile.body.document : {};
  const owner = me.body?.role === "owner";
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <PageHead title="Hồ sơ doanh nghiệp" intro="Thông tin nền agent đọc để hiểu doanh nghiệp: ngành, sản phẩm, khách hàng, giọng văn. Đây không phải lệnh." />
      <Notice ok={ok} error={error} />
      <p><small>Không ghi số điện thoại, email, mật khẩu: các giá trị đó bị lọc trước khi gửi cho model.</small></p>
      {profile.status === 200 ? <p>Phiên bản {text(profile.body?.version)}.</p> : profile.status === 404 ? <p>Chưa có hồ sơ.</p> : <p role="alert">Không tải được hồ sơ (mã {profile.status}).</p>}
      {owner ? (
        <form method="post" action="/actions/profile-save">
          {PROFILE_FIELDS.map(([name, label, max]) => (
            <p key={name}><label>{label}<br />
              {max > 300
                ? <textarea name={name} maxLength={max} rows={4} cols={60} defaultValue={text(doc[name])} />
                : <input name={name} maxLength={max} size={60} defaultValue={text(doc[name])} />}
            </label></p>
          ))}
          <p><label>Cách bán hàng<br />
            <select name="sales_model" defaultValue={doc.sales_model === "marketplace" ? "marketplace" : ""}>
              {SALES_MODELS.map(([value, label]) => <option key={value || "all"} value={value}>{label}</option>)}
            </select>
          </label><br /><small>Chỉ bán trên sàn: menu ẩn Khách hỏi, Báo giá, Hợp đồng, Khách cũ, Tin gửi đi, App kết nối… vì sàn che số điện thoại khách và không cho nhắn ngoài chat của sàn.</small></p>
          <button type="submit">Lưu phiên bản mới</button>
        </form>
      ) : (
        <dl>
          {PROFILE_FIELDS.map(([name, label]) => (<div key={name}><dt>{label}</dt><dd>{text(doc[name]) || "—"}</dd></div>))}
          <div><dt>Cách bán hàng</dt><dd>{(SALES_MODELS.find(([value]) => value === (doc.sales_model || "")) || SALES_MODELS[0])[1]}</dd></div>
        </dl>
      )}
    </main>
  );
}

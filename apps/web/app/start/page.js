import Link from "next/link";
import { Nav, Notice } from "../lib/messages.js";
import { LoadError, PageHead, Panel } from "../lib/PageParts.js";
import { load } from "../lib/session.js";
import { missingView, pageView } from "../lib/start.mjs";

export const dynamic = "force-dynamic";

const SHOP_FORMS = [
  { kind: "kiotviet", name: "KiotViet", shop: "Tên gian hàng (phần đầu địa chỉ đăng nhập)", id: "Client ID", secret: "Mã bảo mật",
    how: "KiotViet → Thiết lập cửa hàng → Thiết lập kết nối API → tạo kết nối tên ONE. Khóa này có toàn quyền trên gian hàng; ONE chỉ đọc, và xóa kết nối trong KiotViet là ONE hết đọc." },
  { kind: "sapo", name: "Sapo", shop: "Tên cửa hàng (phần đầu .mysapo.net)", id: "API Key", secret: "Mật khẩu (API Secret)",
    how: "Sapo → Ứng dụng → Ứng dụng riêng → tạo ứng dụng tên ONE, chỉ cấp quyền Chỉ đọc cho Sản phẩm, Đơn hàng, Khách hàng. Sapo không cho đọc công nợ, tải file công nợ ở dưới." },
];

function Shop({ f }) {
  return (
    <details className="add-source">
      <summary>Nối {f.name}</summary>
      <p><small>{f.how}</small></p>
      <form method="post" action="/actions/start" autoComplete="off">
        <input type="hidden" name="op" value="shop" /><input type="hidden" name="kind" value={f.kind} />
        <p><label>{f.shop}: <input name="shop" maxLength={100} required /></label></p>
        <p><label>{f.id}: <input name="key_id" maxLength={100} required /></label></p>
        <p><label>{f.secret}: <input name="key_secret" type="password" maxLength={200} required autoComplete="off" /></label></p>
        <button type="submit">Nối và đọc dữ liệu</button>
      </form>
    </details>
  );
}

function File({ f, owner }) {
  return (
    <li className="row"><div className="row-text">
      <span className="row-title">{f.label}</span>
      <span className="row-meta">{f.lines.length ? f.lines.join(" · ") : f.why}</span>
      {f.columns.length ? <details><summary>Cột ONE đã nhận ({f.columns.length})</summary><p><small>{f.columns.join(" · ")}. Nếu sai, xóa nguồn này ở <Link href="/sources">Nguồn dữ liệu</Link> rồi tự chỉ cột.</small></p></details> : null}
      {f.failed ? <span className="note-warn">Đọc lỗi. <Link href="/sources">Xem lý do ở Nguồn dữ liệu</Link>.</span> : null}
      {f.missing.length ? <span className="note-warn">File chưa có cột {f.missing.join(", ")} nên ONE chưa nhắc được theo dữ liệu này.</span> : null}
      {owner && f.canUpload ? (
        <form method="post" action="/actions/start-file" encType="multipart/form-data">
          <input type="hidden" name="entity" value={f.key} />
          <label>File {f.label.toLowerCase()} (.xlsx, .csv): <input type="file" name="file" accept=".xlsx,.csv" required /></label>{" "}
          <button type="submit">{f.lines.length ? "Tải file mới" : "Tải lên"}</button>{" "}
          <a href={`/start/mau?loai=${f.key}`}>File mẫu</a>
        </form>
      ) : null}
    </div></li>
  );
}

// ONE-231: from an empty organization to the first processes running, without a server command.
export default async function Start({ searchParams }) {
  const query = await searchParams;
  const me = await load("/me");
  const role = me.body?.role;
  const nav = <Nav role={role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />;
  if (role !== "admin" && role !== "owner") {
    return <main>{nav}<h1>Bắt đầu</h1><p role="alert">Chỉ admin và chủ xem được trang này.</p></main>;
  }
  const owner = role === "owner";
  const market = me.body?.sales_model === "marketplace";
  const res = await load("/org/start");
  const v = pageView(res);
  const missing = missingView(query);
  return (
    <main>
      {nav}
      <PageHead title="Bắt đầu" intro="Đưa dữ liệu bán hàng vào ONE, rồi bật từng việc nhắc. ONE chỉ đọc, không sửa gì trong phần mềm của anh/chị." />
      <Notice ok={query.ok} error={missing ? undefined : query.error} />
      {missing ? <p role="alert">File {missing.file.toLowerCase()} thiếu cột: {missing.names.join(", ")}. Đổi tên cột ở dòng đầu cho giống <a href={`/start/mau?loai=${missing.sample}`}>file mẫu</a> rồi tải lại, hoặc tự chỉ cột ở <Link href="/sources">Nguồn dữ liệu</Link>.</p> : null}
      <LoadError status={res.status} />
      {market ? <p className="empty-box">Cửa hàng chỉ bán trên Shopee, TikTok Shop thì tải file đơn của sàn ở <Link href="/sources">Nguồn dữ liệu</Link>.</p> : null}
      {v && !market ? (
        <>
          <Panel title="1. Đưa dữ liệu vào">
            {v.shops.length ? <p>Đã nối {v.shops.join(", ")}. ONE tự đọc lại mỗi giờ.</p> : null}
            {owner && v.empty ? <>{SHOP_FORMS.map((f) => <Shop key={f.kind} f={f} />)}<p>Hoặc xuất file từ phần mềm đang dùng rồi tải lên, giữ nguyên tên cột:</p></> : null}
            {!owner ? <p>Chỉ chủ (owner) đưa dữ liệu vào và bật việc được.</p> : null}
            <ul className="rows">{v.files.map((f) => <File key={f.key} f={f} owner={owner} />)}</ul>
            <p><small>Số điện thoại và mã số thuế chỉ dùng để nhận ra khách cũ, ONE không lưu số. File là ảnh chụp lúc xuất: tải file mới mỗi tuần để số không cũ.</small></p>
          </Panel>
          <Panel title="2. Bật việc ONE nhắc">
            {v.reading ? <p>ONE đang đọc dữ liệu, số bên dưới còn tăng. Tải lại trang sau khoảng một phút.</p> : null}
            <ul className="rows">
              {v.processes.map((p) => (
                <li key={p.key} className="row"><div className="row-text">
                  <span className="row-title">{p.title}{p.on ? " · đang bật" : ""}</span>
                  <span className="row-meta">{p.note}{p.on || p.would === null ? "" : p.would ? ` Bật bây giờ sẽ có ngay ${p.would} Việc.` : " Bây giờ chưa có Việc nào tới lượt."}</span>
                  {owner ? (
                    <form method="post" action="/actions/start">
                      <input type="hidden" name="op" value="process" /><input type="hidden" name="key" value={p.key} />
                      <input type="hidden" name="to" value={p.on ? "off" : "on"} />
                      <button type="submit" className={p.on ? "btn-quiet" : undefined}>{p.on ? "Tắt" : "Bật"}</button>
                    </form>
                  ) : null}
                </div></li>
              ))}
            </ul>
            <p><small>Bật chỉ mở Việc trong ONE, chưa gửi gì cho khách. Gửi đi vẫn cần anh/chị duyệt.</small></p>
          </Panel>
          <Panel title="3. Làm tiếp">
            {v.unassigned.total ? (
              <div className="note-warn">
                <p>Có {v.unassigned.total} Việc đang mở chưa ai nhận ({v.unassigned.names.join(", ")}).</p>
                <ul>
                  {v.unassigned.off.length ? <li>{v.unassigned.off.join(", ")}: làm một mình thì {owner ? <Link href="/ai-staff">bật AI làm thay</Link> : "nhờ chủ bật AI làm thay"} cho phòng này. AI soạn sẵn tin gửi khách, việc cần người về chủ.</li> : null}
                  {v.unassigned.on.length ? <li>{v.unassigned.on.join(", ")}: đã bật AI làm thay. Việc còn lại đang chờ khách trả lời hoặc chờ tới lượt (mỗi ngày ONE chỉ đưa chủ một số cuộc gọi), không cần làm gì thêm.</li> : null}
                  {v.unassigned.none.length ? <li>{v.unassigned.none.join(", ")}: phòng này chưa giao AI được, cần người nhận.</li> : null}
                  <li>Có nhân viên: {owner ? <Link href="/staff">thêm người vào đúng phòng</Link> : "nhờ chủ thêm người vào đúng phòng"}, rồi bấm Giao tự động theo phòng ở <Link href="/staff">Nhân viên</Link>.</li>
                </ul>
              </div>
            ) : null}
            <p><Link href="/staff">Thêm nhân viên</Link> để chia Việc · <Link href="/profile">Điền hồ sơ doanh nghiệp</Link> để tin soạn đúng giọng · <Link href="/cases">Xem các Việc đã mở</Link></p>
          </Panel>
        </>
      ) : null}
    </main>
  );
}

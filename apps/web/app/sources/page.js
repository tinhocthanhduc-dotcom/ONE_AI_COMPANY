import { Nav, Notice } from "../lib/messages.js";
import { PageHead } from "../lib/PageParts.js";
import { appGates, KIOTVIET_ENTITIES, MARKETPLACE_TEMPLATES, POSTGRES_ENTITIES, SAPO_ENTITIES, SOURCE_ENTITIES } from "../lib/forms.mjs";
import { number, text } from "../lib/report.mjs";
import { load } from "../lib/session.js";
import { vnDateTime } from "../lib/datetime.mjs";

export const dynamic = "force-dynamic";

const KIND = { xlsx_upload: "Tải lên Excel/CSV", google_sheets: "Google Sheets", gsc: "Google Search Console", kiotviet: "KiotViet", sapo: "Sapo", facebook_page: "Facebook Page (đọc tương tác)", google_business: "Google Business Profile (đọc đánh giá)", facebook_messenger: "Facebook Messenger (đọc tin khách nhắn)", postgres_ro: "PostgreSQL chỉ đọc", thanhduc_api: "API dữ liệu của app bán hàng (chỉ đọc)", fake: "Nguồn giả (thử nghiệm)" };
const OTHER_ENTITIES = { search_terms: "Từ khóa tìm kiếm", post_metrics: "Tương tác bài đăng", reviews: "Đánh giá Google", conversations: "Hội thoại Messenger", ink_calls: "Cuộc gọi mực", contracts: "Hợp đồng mực", equipment: "Máy tại khách", pl_months: "Lãi lỗ tháng (app)" };
const STATUS = {
  pending_verification: "chờ xác minh / chờ file", active: "đang dùng", paused: "tạm dừng", failed: "lỗi, cần kiểm tra", deleted: "đã xóa",
};
const RUN = { queued: "đang chờ", running: "đang chạy", succeeded: "xong", failed: "lỗi", cancelled: "đã hủy" };
// Run error codes (never cell values) → what the owner should do.
const RUN_ERRORS = {
  no_file: "Chưa có file, hãy tải file lên.",
  verify_failed: "Không xác minh được nguồn (mã xác minh sai, đã bị xóa, hoặc bảng tính đang gắn với nơi khác).",
  zip_ratio: "File bị nén bất thường, đã từ chối.", zip_too_large: "File giải nén quá lớn, đã từ chối.",
  zip_too_many_entries: "File có cấu trúc bất thường, đã từ chối.", macro_file: "File có macro, hãy lưu lại dạng .xlsx thường.",
  encrypted_file: "File có mật khẩu, hãy bỏ mật khẩu rồi tải lại.", old_excel_format: "File Excel đời cũ (.xls), hãy lưu lại dạng .xlsx.",
  csv_encoding: "File CSV không phải UTF-8, hãy lưu dạng \"CSV UTF-8\".", bad_xlsx: "Không đọc được file Excel.", bad_csv: "Không đọc được file CSV.",
  sheet_not_found: "Không thấy sheet đã khai báo trong file.", too_many_rows: "File quá 50.000 dòng.", too_many_cells: "File có cấu trúc bất thường (quá nhiều ô), đã từ chối.",
  too_many_blank_rows: "File có quá nhiều dòng trống (trên 10.000), hãy xóa dòng trống rồi tải lại.", format_mismatch: "File không đúng định dạng.",
  sheet_access_lost: "ONE mất quyền xem bảng tính (đã bỏ chia sẻ?).", provider_unavailable: "Google tạm thời không phản hồi, sẽ thử lại lần sau.",
  provider_auth_failed: "Tài khoản dịch vụ Google của máy chủ không đăng nhập được, báo quản trị.", response_too_large: "Bảng tính quá lớn.",
  service_account_invalid: "Khóa tài khoản dịch vụ trên máy chủ không hợp lệ, báo quản trị.", egress_refused: "Máy chủ chặn kết nối ra ngoài.",
  token_not_page: "Token không phải token của đúng Page đã khai báo (token cá nhân hoặc Page khác).", no_access: "Token/khóa không đủ quyền đọc.",
  host_not_allowed: "Máy chủ chưa cho phép kết nối tới địa chỉ database này (người vận hành thêm vào ONE_PG_SOURCE_HOSTS).",
  no_database: "Không có database với tên đã khai báo.", no_view: "Database chưa có view one_export cho loại dữ liệu này.",
  role_too_powerful: "Tài khoản database có quyền quản trị; hãy dùng tài khoản chỉ được đọc.",
  role_can_write: "Tài khoản database có quyền ghi hoặc sở hữu bảng; hãy dùng tài khoản chỉ được SELECT các view one_export.",
  provider_timeout: "Truy vấn quá 30 giây, hãy làm view gọn hơn.", bad_config: "Cấu hình nguồn không hợp lệ.",
  template_mismatch: "File không phải file xuất đơn hàng của sàn đã chọn (thiếu cột Mã đơn hàng, Ngày đặt hàng hoặc Số lượng). Hãy xuất lại ở mục Đơn hàng của Kênh Người Bán / Seller Center.",
  secret_error: "Không mở được thông tin kết nối.", connector_error: "Lỗi khi đọc nguồn.", kind_disabled: "Loại nguồn này chưa bật trên máy chủ.",
};
// ONE-208: the shared texts above speak of Google; these kinds hold a key or account of their own.
const GOOGLE_KINDS = new Set(["google_sheets", "gsc"]);
function runError(kind, code) {
  if (code === "provider_auth_failed" && kind === "thanhduc_api") return "App từ chối khóa (tạo khóa mới trong app thì khóa cũ hết hiệu lực). Dán khóa mới ở mục Đổi khóa đầu trang.";
  if (code === "provider_auth_failed" && !GOOGLE_KINDS.has(kind)) return "Khóa/tài khoản kết nối bị từ chối (sai, hết hạn hoặc đã bị thu hồi).";
  if (code === "provider_unavailable" && kind === "thanhduc_api") return "App bán hàng tạm thời không phản hồi, sẽ thử lại lần sau.";
  return RUN_ERRORS[code] || `Mã lỗi: ${text(code)}.`;
}
const fieldLabel = (entity, key) => SOURCE_ENTITIES[entity]?.fields.find(([k]) => k === key)?.[1] || text(key);
const sources = (r) => (r.status === 200 && Array.isArray(r.body) ? r.body.slice(0, 50) : []);
const fmt = (v) => new Intl.NumberFormat("vi-VN").format(number(v) ?? 0);
const when = (v) => vnDateTime(v) || "—";

function LastRun({ run, kind }) {
  if (!run || typeof run !== "object") return <>Chưa đồng bộ lần nào.</>;
  const status = RUN[run.status] || text(run.status);
  const error = run.error_code ? ` ${runError(kind, run.error_code)}` : "";
  return <>{status} lúc {when(run.finished_at || run.created_at)}: nhận {fmt(run.rows_received)} dòng, ghi {fmt(run.rows_written)}, bỏ qua {fmt(run.rows_skipped)}.{error}</>;
}

export default async function Sources({ searchParams }) {
  const { ok, error } = await searchParams;
  const me = await load("/me");
  const role = me.body?.role;
  if (role !== "admin" && role !== "owner") {
    return (<main><Nav role={role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} /><h1>Nguồn dữ liệu</h1><p role="alert">Chỉ admin và owner xem được nguồn dữ liệu.</p></main>);
  }
  const owner = role === "owner";
  const list = await load("/org/data-sources");
  const connectors = await load("/org/data-sources/connectors");
  const saEmail = typeof connectors.body?.google_sheets?.service_account_email === "string" ? connectors.body.google_sheets.service_account_email : null;
  const rows = sources(list);
  // ONE-166: a shop that sells only on Shopee / TikTok Shop sees the marketplace files first, without the sales-software sources.
  const market = me.body?.sales_model === "marketplace";
  const template = (s) => (s.kind === "xlsx_upload" && typeof s.config?.template === "string" ? MARKETPLACE_TEMPLATES[s.config.template] || null : null);
  return (
    <main>
      <Nav role={role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <PageHead title="Nguồn dữ liệu" intro="Nơi ONE đọc bán hàng, kho, công nợ của doanh nghiệp vào bảng chung để agent phân tích. ONE chỉ đọc, không sửa dữ liệu gốc." />
      <Notice ok={ok} error={error} />
      <p><small>Không lưu số điện thoại, email, địa chỉ khách.</small></p>
      {appGates(rows).map((g) => (
        <section key={g.key}>
          <h2>Đổi khóa app bán hàng</h2>
          {g.rejected ? <p role="alert">App đang từ chối khóa của {fmt(g.rejected)}/{fmt(g.sources)} nguồn: số của các nguồn này dừng ở lần đồng bộ cuối.</p> : null}
          <p>Cổng <code>{g.key}</code>: {fmt(g.sources)} nguồn dùng chung một khóa. App chỉ giữ một khóa ONE còn hiệu lực, nên mỗi lần tạo khóa mới trong app, dán khóa đó vào đây một lần cho tất cả.</p>
          {owner ? (
            <form method="post" action="/actions/source-app-key" autoComplete="off">
              <input type="hidden" name="host" value={g.host} />
              <input type="hidden" name="port" value={g.port} />
              <label>Khóa mới (bắt đầu bằng tdai_): <input name="secret" type="password" maxLength={205} required autoComplete="off" /></label>{" "}
              <button type="submit">Đổi khóa cho {fmt(g.sources)} nguồn và đồng bộ</button>
            </form>
          ) : <p><small>Chỉ chủ (owner) đổi được khóa.</small></p>}
        </section>
      ))}
      {list.status !== 200 ? <p role="alert">Không tải được danh sách (mã {list.status}).</p> : rows.length === 0 ? <p>Chưa có nguồn nào.</p> : rows.map((s) => (
        <section key={text(s.id)}>
          <h2>{text(s.name)}</h2>
          <p>{template(s) ? `File đơn hàng ${template(s)} (tự nhận cột)` : KIND[s.kind] || text(s.kind)} · {SOURCE_ENTITIES[s.entity]?.label || OTHER_ENTITIES[s.entity] || text(s.entity)} · Trạng thái: {STATUS[s.status] || text(s.status)}</p>
          {s.kind === "google_sheets" ? (
            <p>Bảng tính: <code>{text(s.source_ref)}</code>, sheet dữ liệu <code>{text(s.config?.sheet)}</code>, dòng tên cột {text(s.config?.header_row || 1)}.
              {" "}Mã xác minh (đặt ở ô A1 của sheet <code>ONE_VERIFY</code>, giữ nguyên suốt thời gian dùng): <code>{text(s.verify_code)}</code></p>
          ) : null}
          {s.kind === "gsc" ? (
            <p>Property: <code>{text(s.source_ref)}</code>. Mã xác minh (giữ nguyên suốt thời gian dùng): <code>{text(s.verify_code)}</code>. Đặt mã bằng một trong hai cách: file <code>one-verify.txt</code> ở gốc website chứa đúng mã, hoặc thẻ <code>{`<meta name="one-verify" content="${text(s.verify_code)}">`}</code> trong phần head trang chủ.</p>
          ) : null}
          {s.kind === "kiotviet" ? <p>Gian hàng KiotViet: <code>{text(s.config?.retailer)}</code>. {s.has_secret ? "Đã lưu khóa kết nối (không hiển thị lại)." : "Chưa có khóa kết nối."}</p> : null}
          {s.kind === "thanhduc_api" ? <p>Cổng: <code>http://{text(s.config?.host)}:{text(s.config?.port)}/one/v1</code>. {s.config?.mode === "primary" ? "Nguồn chính: ghi vào dữ liệu kinh doanh." : "Chế độ so sánh: chỉ đối chiếu với nguồn chính, chưa ghi dữ liệu."} {s.has_secret ? "Đã lưu khóa (không hiển thị lại)." : "Chưa có khóa."}</p> : null}
          {s.kind === "postgres_ro" ? <p>Database: <code>{text(s.config?.host)}:{text(s.config?.port)}/{text(s.config?.database)}</code>, view <code>one_export.{text(s.entity)}</code>. {s.has_secret ? "Đã lưu tài khoản đọc (không hiển thị lại)." : "Chưa có tài khoản đọc."}</p> : null}
          {s.kind === "sapo" ? <p>Cửa hàng Sapo: <code>{text(s.config?.store)}.mysapo.net</code>. {s.has_secret ? "Đã lưu khóa ứng dụng (không hiển thị lại)." : "Chưa có khóa ứng dụng."}</p> : null}
          {s.file && typeof s.file === "object" ? <p>File hiện tại: {text(s.file.format).toUpperCase()}, {fmt(s.file.size_bytes)} byte, tải lên {when(s.file.uploaded_at)}.</p> : null}
          <p>Lần đồng bộ gần nhất: <LastRun run={s.last_run} kind={s.kind} /></p>
          {s.kind === "facebook_messenger" ? <p>Page ID: <code>{text(s.config?.page_id)}</code>. {s.has_secret ? "Đã lưu token đọc tin (không hiển thị lại)." : "Chưa có token."}</p> : null}
          {s.kind === "facebook_page" ? <p>Page ID: <code>{text(s.config?.page_id)}</code>. {s.has_secret ? "Đã lưu token đọc (không hiển thị lại)." : "Chưa có token."}</p> : null}
          {s.kind === "google_business" ? <p>Địa điểm: <code>{text(s.source_ref)}</code>. {s.has_secret ? "Đã lưu thông tin OAuth (không hiển thị lại)." : "Chưa có thông tin OAuth."}</p> : null}
          {template(s) || s.kind === "gsc" || s.kind === "kiotviet" || s.kind === "sapo" || s.kind === "postgres_ro" || s.kind === "thanhduc_api" || s.kind === "facebook_page" || s.kind === "google_business" || s.kind === "facebook_messenger" ? null : <p>Cột đã ánh xạ: {Object.entries(s.mapping && typeof s.mapping === "object" ? s.mapping : {}).slice(0, 20).map(([k, v]) => `${fieldLabel(s.entity, k)} ← cột "${text(v)}"`).join(", ")}</p>}
          {owner && s.kind === "xlsx_upload" ? (
            <form method="post" action="/actions/source-upload" encType="multipart/form-data">
              <input type="hidden" name="source_id" value={text(s.id)} />
              <label>File Excel (.xlsx) hoặc CSV UTF-8, tối đa 5 MB: <input type="file" name="file" accept=".xlsx,.csv" required /></label>
              <button type="submit">Tải lên và đồng bộ</button>
            </form>
          ) : null}
          <form method="post" action="/actions/source-sync" style={{ display: "inline" }}>
            <input type="hidden" name="source_id" value={text(s.id)} />
            <button type="submit">Đồng bộ ngay</button>
          </form>
          {owner ? (
            <form method="post" action="/actions/source-delete" style={{ display: "inline", marginLeft: "1em" }}>
              <input type="hidden" name="source_id" value={text(s.id)} />
              <label>Gõ XOA để xóa: <input name="confirm" size={5} maxLength={10} /></label>
              <button type="submit">Xóa nguồn</button>
            </form>
          ) : null}
        </section>
      ))}
      {owner ? <h2 className="section-title">Thêm nguồn dữ liệu</h2> : null}
      {owner ? (
        <details className="panel add-source" open={market || rows.length === 0}>
          <summary>Đơn hàng Shopee / TikTok Shop (tải file xuất từ sàn, không cần khai báo cột)</summary>
          <p>ONE đọc đúng mẫu file xuất đơn của sàn: doanh thu, sản phẩm bán chạy, đơn hủy/trả và khách mua lại. Tải file mới mỗi tuần hoặc mỗi tháng; đơn của file cũ vẫn giữ.</p>
          <p><small>Sàn che số điện thoại và địa chỉ người mua; ONE chỉ giữ mã băm của tên tài khoản người mua để đếm khách mua lại, không lưu tên, số điện thoại hay địa chỉ.</small></p>
          {[["shopee_orders", "Kênh Người Bán Shopee → Đơn hàng → Tất cả → chọn khoảng ngày → Xuất → tải file Excel về."],
            ["tiktok_orders", "TikTok Shop Seller Center → Đơn hàng → Quản lý đơn hàng → Xuất đơn hàng → chọn khoảng ngày, định dạng Excel hoặc CSV → tải về."]].map(([key, how]) => (
            <form key={key} method="post" action="/actions/source-marketplace" encType="multipart/form-data">
              <input type="hidden" name="template" value={key} />
              <h3>{MARKETPLACE_TEMPLATES[key]}</h3>
              <p><small>{how}</small></p>
              <label>File (.xlsx hoặc .csv), tối đa 5 MB: <input type="file" name="file" accept=".xlsx,.csv" required /></label>
              <button type="submit">Tải lên và đồng bộ</button>
            </form>
          ))}
        </details>
      ) : null}
      {owner ? (
        <details className="panel add-source">
          <summary>Thêm nguồn Google Sheets</summary>
          {saEmail ? (
            <>
              <ol>
                <li>Trong bảng tính, bấm Chia sẻ và thêm email <code>{saEmail}</code> với quyền <b>Người xem</b>.</li>
                <li>Khai báo nguồn bên dưới (dán đường link bảng tính, tên sheet chứa dữ liệu, tên cột).</li>
                <li>Tạo thêm một sheet tên <code>ONE_VERIFY</code> và dán mã xác minh hiện ở mục của nguồn vừa tạo vào ô A1, rồi bấm Đồng bộ ngay.</li>
              </ol>
              <p>Mã xác minh chứng minh bảng tính là của doanh nghiệp anh/chị. Xóa hoặc đổi mã thì ONE dừng đọc bảng tính đó.</p>
              {Object.entries(SOURCE_ENTITIES).map(([entity, def]) => (
                <details key={entity}>
                  <summary>{def.label}</summary>
                  <form method="post" action="/actions/source-create">
                    <input type="hidden" name="kind" value="google_sheets" />
                    <input type="hidden" name="entity" value={entity} />
                    <p><label>Tên nguồn: <input name="name" maxLength={100} required defaultValue={`${def.label} (Google Sheets)`} /></label></p>
                    <p><label>Link hoặc ID bảng tính: <input name="spreadsheet" size={60} maxLength={300} required /></label></p>
                    <p><label>Tên sheet chứa dữ liệu: <input name="sheet" maxLength={100} required /></label></p>
                    <p><label>Dòng chứa tên cột: <input name="header_row" type="number" min={1} max={20} defaultValue={1} required /></label></p>
                    {def.fields.map(([key, label, required]) => (
                      <p key={key}><label>{label}{required ? " (bắt buộc)" : ""}: cột <input name={`col_${key}`} maxLength={100} required={required} defaultValue={required ? label : ""} /></label></p>
                    ))}
                    <button type="submit">Tạo nguồn</button>
                  </form>
                </details>
              ))}
            </>
          ) : <p>Kết nối Google Sheets chưa bật trên máy chủ (thiếu tài khoản dịch vụ).</p>}
        </details>
      ) : null}
      {owner ? (
        <details className="panel add-source">
          <summary>Thêm nguồn Google Search Console (từ khóa cho Marketing)</summary>
          {saEmail ? (
            <>
              <ol>
                <li>Trong Search Console, vào Cài đặt → Người dùng và quyền → Thêm người dùng: email <code>{saEmail}</code>, quyền <b>Hạn chế</b>.</li>
                <li>Khai báo property bên dưới, đúng như hiện trong Search Console (ví dụ <code>https://tenmien.vn/</code> hoặc <code>sc-domain:tenmien.vn</code>).</li>
                <li>Đặt mã xác minh hiện ở mục nguồn vừa tạo lên website (file <code>one-verify.txt</code> hoặc thẻ meta), rồi bấm Đồng bộ ngay.</li>
              </ol>
              <p>Mã xác minh chứng minh website là của doanh nghiệp anh/chị. ONE chỉ đọc truy vấn, trang, lượt hiển thị, lượt nhấp, vị trí của 28 ngày gần nhất; nên đặt lịch đồng bộ 1 lần/ngày.</p>
              <form method="post" action="/actions/source-create">
                <input type="hidden" name="kind" value="gsc" />
                <p><label>Tên nguồn: <input name="name" maxLength={100} required defaultValue="Search Console" /></label></p>
                <p><label>Property: <input name="property" size={50} maxLength={200} required placeholder="https://tenmien.vn/" /></label></p>
                <button type="submit">Tạo nguồn</button>
              </form>
            </>
          ) : <p>Kết nối Google chưa bật trên máy chủ (thiếu tài khoản dịch vụ).</p>}
        </details>
      ) : null}
      {owner && !market ? (
        <details className="panel add-source">
          <summary>Thêm nguồn KiotViet</summary>
          <p role="note"><b>Lưu ý:</b> khóa kết nối KiotViet có <b>toàn quyền</b> trên gian hàng (tạo đơn, sửa giá…). ONE chỉ dùng để <b>đọc</b>, khóa được mã hóa và chỉ dịch vụ đồng bộ mở được. Hãy tạo một kết nối <b>riêng cho ONE</b> và xóa nó trong KiotViet khi ngừng dùng.</p>
          <ol>
            <li>Trong KiotViet: Thiết lập cửa hàng → Thiết lập kết nối API → tạo kết nối mới tên &ldquo;ONE&rdquo;, lấy Client ID và Mã bảo mật.</li>
            <li>Tên gian hàng là phần đầu địa chỉ đăng nhập (ví dụ <code>thanhduc</code> trong thanhduc.kiotviet.vn).</li>
            <li>Tạo mỗi loại dữ liệu cần đọc bên dưới (dùng cùng một khóa), rồi bấm Đồng bộ ngay. Nên tạo Sản phẩm và Khách hàng trước.</li>
          </ol>
          <p>ONE không lưu số điện thoại, email, địa chỉ khách hay ghi chú hóa đơn.</p>
          {Object.entries(KIOTVIET_ENTITIES).map(([entity, label]) => (
            <details key={entity}>
              <summary>{label}</summary>
              <form method="post" action="/actions/source-create" autoComplete="off">
                <input type="hidden" name="kind" value="kiotviet" />
                <input type="hidden" name="entity" value={entity} />
                <p><label>Tên nguồn: <input name="name" maxLength={100} required defaultValue={`${label} (KiotViet)`} /></label></p>
                <p><label>Tên gian hàng: <input name="retailer" maxLength={64} required pattern="[a-z0-9][a-z0-9-]{1,63}" /></label></p>
                <p><label>Client ID: <input name="client_id" maxLength={100} required /></label></p>
                <p><label>Mã bảo mật (Client Secret): <input name="client_secret" type="password" maxLength={200} required /></label></p>
                <button type="submit">Tạo nguồn</button>
              </form>
            </details>
          ))}
        </details>
      ) : null}
      {owner && !market ? (
        <details className="panel add-source">
          <summary>Thêm nguồn Sapo</summary>
          <ol>
            <li>Trong trang quản trị Sapo: Ứng dụng → Ứng dụng riêng → Tạo ứng dụng riêng tên &ldquo;ONE&rdquo;. Cấp quyền <b>Chỉ đọc</b> cho Sản phẩm, Đơn hàng, Khách hàng; mọi quyền khác để <b>Không cho phép</b>.</li>
            <li>Lưu lại API Key và Mật khẩu (API Secret) của ứng dụng.</li>
            <li>Tên cửa hàng là phần đầu địa chỉ quản trị (ví dụ <code>thanhduc</code> trong thanhduc.mysapo.net).</li>
            <li>Tạo từng loại dữ liệu bên dưới (dùng cùng một khóa), nên tạo Sản phẩm và Khách hàng trước, rồi bấm Đồng bộ ngay.</li>
          </ol>
          <p>ONE chỉ đọc. Không lưu số điện thoại, email, địa chỉ khách hay ghi chú đơn. Sapo không có công nợ khách qua API nên không có mục công nợ. Khi ngừng dùng ONE, hãy xóa ứng dụng riêng này trong Sapo.</p>
          {Object.entries(SAPO_ENTITIES).map(([entity, label]) => (
            <details key={entity}>
              <summary>{label}</summary>
              <form method="post" action="/actions/source-create" autoComplete="off">
                <input type="hidden" name="kind" value="sapo" />
                <input type="hidden" name="entity" value={entity} />
                <p><label>Tên nguồn: <input name="name" maxLength={100} required defaultValue={`${label} (Sapo)`} /></label></p>
                <p><label>Tên cửa hàng: <input name="store" maxLength={80} required /></label></p>
                <p><label>API Key: <input name="api_key" maxLength={64} required /></label></p>
                <p><label>Mật khẩu (API Secret): <input name="api_secret" type="password" maxLength={64} required /></label></p>
                <button type="submit">Tạo nguồn</button>
              </form>
            </details>
          ))}
        </details>
      ) : null}
      {owner && !market ? (
        <details className="panel add-source">
          <summary>Thêm nguồn PostgreSQL chỉ đọc (hệ thống riêng của doanh nghiệp)</summary>
          <ol>
            <li>Trong database của doanh nghiệp: tạo schema <code>one_export</code>, mỗi loại dữ liệu một view có cột theo tên chuẩn của ONE (ví dụ <code>external_id</code>, <code>name</code>, <code>price</code>), và một tài khoản <b>chỉ được SELECT</b> các view đó (không quản trị, không ghi, không sở hữu bảng).</li>
            <li>Người vận hành máy chủ ONE cho phép địa chỉ database (biến <code>ONE_PG_SOURCE_HOSTS</code> của dịch vụ đồng bộ, xem docs/ONBOARDING.md).</li>
            <li>Tạo từng loại dữ liệu bên dưới (cùng một tài khoản), nên tạo Sản phẩm và Khách hàng trước, rồi Đơn bán, Dòng đơn bán, Tồn kho, Công nợ; bấm Đồng bộ ngay.</li>
          </ol>
          <p>ONE chỉ chạy <code>SELECT * FROM one_export.&lt;loại&gt;</code> trong giao dịch chỉ đọc, tối đa 30 giây, và chỉ giữ các cột tên chuẩn: cột khác (số điện thoại, email, địa chỉ) bị bỏ qua. Tài khoản có quyền ghi sẽ bị từ chối.</p>
          {Object.entries(POSTGRES_ENTITIES).map(([entity, label]) => (
            <details key={entity}>
              <summary>{label}</summary>
              <form method="post" action="/actions/source-create" autoComplete="off">
                <input type="hidden" name="kind" value="postgres_ro" />
                <input type="hidden" name="entity" value={entity} />
                <p><label>Tên nguồn: <input name="name" maxLength={100} required defaultValue={`${label.split(" (")[0]} (database)`} /></label></p>
                <p><label>Địa chỉ database (host): <input name="host" maxLength={253} required /></label></p>
                <p><label>Cổng: <input name="port" maxLength={5} required defaultValue="5432" inputMode="numeric" /></label></p>
                <p><label>Tên database: <input name="database" maxLength={63} required /></label></p>
                <p><label>Tài khoản đọc: <input name="role" maxLength={63} required /></label></p>
                <p><label>Mật khẩu: <input name="password" type="password" maxLength={200} required /></label></p>
                <button type="submit">Tạo nguồn</button>
              </form>
            </details>
          ))}
        </details>
      ) : null}
      {owner ? (
        <details className="panel add-source">
          <summary>Thêm nguồn Facebook Page (đo tương tác bài)</summary>
          <ol>
            <li>Dùng token Page có quyền <code>pages_read_engagement</code> và <code>read_insights</code> (cùng app Meta đã tạo cho kênh đăng). Nên tạo token riêng cho việc đọc.</li>
            <li>Page ID là dãy số trong trang Giới thiệu của Page.</li>
            <li>Tạo nguồn rồi bấm Đồng bộ ngay; nên đặt lịch 1 lần/ngày.</li>
          </ol>
          <p>ONE chỉ đọc bài của chính Page trong 90 ngày: lượt cảm xúc, bình luận, chia sẻ, lượt xem, lượt nhấp. Không đọc tên hay nội dung bình luận của người khác. Token được mã hóa, chỉ dịch vụ đồng bộ mở được (tách khỏi token dùng để đăng bài).</p>
          <form method="post" action="/actions/source-create" autoComplete="off">
            <input type="hidden" name="kind" value="facebook_page" />
            <p><label>Tên nguồn: <input name="name" maxLength={100} required defaultValue="Facebook Page" /></label></p>
            <p><label>Page ID: <input name="page_id" maxLength={25} required inputMode="numeric" /></label></p>
            <p><label>Token Page: <input name="access_token" type="password" maxLength={500} required /></label></p>
            <button type="submit">Tạo nguồn</button>
          </form>
        </details>
      ) : null}
      {owner ? (
        <details className="panel add-source">
          <summary>Thêm nguồn Facebook Messenger (tin khách nhắn Page)</summary>
          <ol>
            <li>Trong app Meta của cửa hàng, xin quyền <code>pages_messaging</code>, <code>pages_read_engagement</code>, <code>pages_manage_metadata</code> ở mức Advanced Access (cần App Review và xác minh doanh nghiệp; nếu chưa có, chỉ đọc được tin của người có vai trò trên Page).</li>
            <li>Tạo token Page bằng tài khoản có quyền Tin nhắn trên Page. Kênh đăng Facebook (trang Kênh đăng) phải dùng token của cùng Page có quyền <code>pages_messaging</code> thì mới gửi trả lời được.</li>
            <li>Tạo nguồn rồi bấm Đồng bộ ngay; nên đặt lịch 15 phút/lần vì khách chỉ được trả lời trong 24 giờ.</li>
          </ol>
          <p>ONE đọc hội thoại có tin mới trong 7 ngày: giờ tin cuối của khách và của Page, nội dung các tin khách gửi sau lần Page trả lời cuối (số điện thoại, email bị che khi lưu). Không lưu tên khách. Agent Customer Care soạn nháp; chủ duyệt từng tin mới gửi. Hội thoại khách không nhắn thêm 30 ngày bị xóa. Token được mã hóa, chỉ dịch vụ đồng bộ mở được.</p>
          <form method="post" action="/actions/source-create" autoComplete="off">
            <input type="hidden" name="kind" value="facebook_messenger" />
            <p><label>Tên nguồn: <input name="name" maxLength={100} required defaultValue="Messenger" /></label></p>
            <p><label>Page ID: <input name="page_id" maxLength={25} required inputMode="numeric" /></label></p>
            <p><label>Token Page: <input name="access_token" type="password" maxLength={500} required /></label></p>
            <button type="submit">Tạo nguồn</button>
          </form>
        </details>
      ) : null}
      {owner && !market ? (
        <details className="panel add-source">
          <summary>Thêm nguồn Google Business Profile (đọc đánh giá)</summary>
          <ol>
            <li>Hồ sơ doanh nghiệp trên Google phải đã xác minh trên 60 ngày. Tạo một project Google Cloud, xin quyền Business Profile API (form &ldquo;Application for Basic API Access&rdquo; của Google, thường mất vài ngày), rồi bật My Business API.</li>
            <li>Tạo OAuth client (loại Web hoặc Desktop) trong project đó; người quản lý hồ sơ cấp quyền <code>business.manage</code> một lần để lấy refresh token (ví dụ qua OAuth Playground với client của mình).</li>
            <li>Account ID và Location ID là dãy số trong đường dẫn <code>accounts/…/locations/…</code> của địa điểm.</li>
            <li>Tạo nguồn rồi bấm Đồng bộ ngay; nên đặt lịch 1 lần/ngày.</li>
          </ol>
          <p>ONE chỉ đọc: số sao, thời gian, nội dung đánh giá (số điện thoại, email bị che khi lưu), đã trả lời hay chưa. Không lưu tên hay ảnh người đánh giá. Agent Customer Care soạn nháp trả lời để chủ duyệt và tự dán lên Google; ONE chưa đăng trả lời. Thông tin OAuth được mã hóa, chỉ dịch vụ đồng bộ mở được.</p>
          <form method="post" action="/actions/source-create" autoComplete="off">
            <input type="hidden" name="kind" value="google_business" />
            <p><label>Tên nguồn: <input name="name" maxLength={100} required defaultValue="Đánh giá Google" /></label></p>
            <p><label>Account ID: <input name="account_id" maxLength={30} required inputMode="numeric" /></label></p>
            <p><label>Location ID: <input name="location_id" maxLength={30} required inputMode="numeric" /></label></p>
            <p><label>OAuth client ID: <input name="client_id" maxLength={200} required /></label></p>
            <p><label>OAuth client secret: <input name="client_secret" type="password" maxLength={100} required /></label></p>
            <p><label>Refresh token: <input name="refresh_token" type="password" maxLength={512} required /></label></p>
            <button type="submit">Tạo nguồn</button>
          </form>
        </details>
      ) : null}
      {owner ? (
        <details className="panel add-source">
          <summary>Thêm nguồn Excel/CSV</summary>
          <p>Bước 1: khai báo nguồn và tên cột trong file (dòng đầu tiên của sheet là tên cột). Bước 2: tải file lên ở mục của nguồn vừa tạo. Mỗi lần tải lên, dữ liệu cũ của nguồn được thay bằng nội dung file mới. ONE chỉ đọc giá trị đã lưu trong ô, không chạy công thức hay macro.</p>
          {Object.entries(SOURCE_ENTITIES).map(([entity, def]) => (
            <details key={entity}>
              <summary>{def.label}</summary>
              <form method="post" action="/actions/source-create">
                <input type="hidden" name="entity" value={entity} />
                <p><label>Tên nguồn: <input name="name" maxLength={100} required defaultValue={`${def.label} (Excel)`} /></label></p>
                <p><label>Tên sheet (để trống = sheet đầu tiên): <input name="sheet" maxLength={100} /></label></p>
                {def.fields.map(([key, label, required]) => (
                  <p key={key}><label>{label}{required ? " (bắt buộc)" : ""}: cột <input name={`col_${key}`} maxLength={100} required={required} defaultValue={required ? label : ""} /></label></p>
                ))}
                <button type="submit">Tạo nguồn</button>
              </form>
            </details>
          ))}
        </details>
      ) : null}
    </main>
  );
}

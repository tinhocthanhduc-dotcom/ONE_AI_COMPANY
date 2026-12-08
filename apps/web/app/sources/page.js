import { Nav, Notice } from "../lib/messages.js";
import { SOURCE_ENTITIES } from "../lib/forms.mjs";
import { number, text } from "../lib/report.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

const KIND = { xlsx_upload: "Tải lên Excel/CSV", google_sheets: "Google Sheets", fake: "Nguồn giả (thử nghiệm)" };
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
  sheet_not_found: "Không thấy sheet đã khai báo trong file.", too_many_rows: "File quá 50.000 dòng.", format_mismatch: "File không đúng định dạng.",
  secret_error: "Không mở được thông tin kết nối.", connector_error: "Lỗi khi đọc nguồn.", kind_disabled: "Loại nguồn này chưa bật trên máy chủ.",
};
const fieldLabel = (entity, key) => SOURCE_ENTITIES[entity]?.fields.find(([k]) => k === key)?.[1] || text(key);
const sources = (r) => (r.status === 200 && Array.isArray(r.body) ? r.body.slice(0, 50) : []);
const fmt = (v) => new Intl.NumberFormat("vi-VN").format(number(v) ?? 0);
const when = (v) => (typeof v === "string" ? new Date(v).toLocaleString("vi-VN", { timeZone: "Asia/Ho_Chi_Minh" }) : "—");

function LastRun({ run }) {
  if (!run || typeof run !== "object") return <>Chưa đồng bộ lần nào.</>;
  const status = RUN[run.status] || text(run.status);
  const error = run.error_code ? ` ${RUN_ERRORS[run.error_code] || `Mã lỗi: ${text(run.error_code)}.`}` : "";
  return <>{status} lúc {when(run.finished_at || run.created_at)}: nhận {fmt(run.rows_received)} dòng, ghi {fmt(run.rows_written)}, bỏ qua {fmt(run.rows_skipped)}.{error}</>;
}

export default async function Sources({ searchParams }) {
  const { ok, error } = await searchParams;
  const me = await load("/me");
  const role = me.body?.role;
  if (role !== "admin" && role !== "owner") {
    return (<main><Nav role={role} /><h1>Nguồn dữ liệu</h1><p role="alert">Chỉ admin và owner xem được nguồn dữ liệu.</p></main>);
  }
  const owner = role === "owner";
  const list = await load("/org/data-sources");
  const rows = sources(list);
  return (
    <main>
      <Nav role={role} />
      <h1>Nguồn dữ liệu</h1>
      <Notice ok={ok} error={error} />
      <p>Dữ liệu bán hàng, kho, công nợ của doanh nghiệp được đọc từ các nguồn này vào bảng chung để agent phân tích. ONE chỉ đọc, không sửa dữ liệu gốc. Không lưu số điện thoại, email, địa chỉ khách.</p>
      {list.status !== 200 ? <p role="alert">Không tải được danh sách (mã {list.status}).</p> : rows.length === 0 ? <p>Chưa có nguồn nào.</p> : rows.map((s) => (
        <section key={text(s.id)}>
          <h2>{text(s.name)}</h2>
          <p>{KIND[s.kind] || text(s.kind)} · {SOURCE_ENTITIES[s.entity]?.label || text(s.entity)} · Trạng thái: {STATUS[s.status] || text(s.status)}</p>
          {s.kind === "google_sheets" && s.status === "pending_verification" ? (
            <p>Mã xác minh: tạo sheet tên <code>ONE_VERIFY</code> trong bảng tính và dán vào ô A1: <code>{text(s.verify_code)}</code></p>
          ) : null}
          {s.file && typeof s.file === "object" ? <p>File hiện tại: {text(s.file.format).toUpperCase()}, {fmt(s.file.size_bytes)} byte, tải lên {when(s.file.uploaded_at)}.</p> : null}
          <p>Lần đồng bộ gần nhất: <LastRun run={s.last_run} /></p>
          <p>Cột đã ánh xạ: {Object.entries(s.mapping && typeof s.mapping === "object" ? s.mapping : {}).slice(0, 20).map(([k, v]) => `${fieldLabel(s.entity, k)} ← cột "${text(v)}"`).join(", ")}</p>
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
      {owner ? (
        <section>
          <h2>Thêm nguồn Excel/CSV</h2>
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
        </section>
      ) : null}
    </main>
  );
}

import { isUuid } from "../lib/api.mjs";
import { OFF_BY_DEFAULT, SCOPES } from "../lib/apps.mjs";
import { Nav, Notice } from "../lib/messages.js";
import { PageHead } from "../lib/PageParts.js";
import { text } from "../lib/report.mjs";
import { load } from "../lib/session.js";
import { vnDateTime } from "../lib/datetime.mjs";

export const dynamic = "force-dynamic";


// ONE-114: ONE keeps goals, Việc, KPI and money; a department app does the work and reports what is waiting.
// The owner connects each app with its own key (shown once) and can revoke it.
export default async function Apps({ searchParams }) {
  const { ok, error } = await searchParams;
  const me = await load("/me");
  const data = await load("/org/apps");
  const body = data.status === 200 && data.body && typeof data.body === "object" ? data.body : null;
  const apps = Array.isArray(body?.apps) ? body.apps.filter((a) => isUuid(a?.id)) : [];
  const sources = Array.isArray(body?.sources) ? body.sources.filter((x) => isUuid(x?.id)) : [];
  const departments = Array.isArray(body?.departments) ? body.departments.filter((d) => typeof d?.key === "string") : [];
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <PageHead title="App kết nối" intro="Phần mềm phòng ban nối vào ONE bằng khóa riêng: gửi việc chờ và nhận việc giao." />
      <Notice ok={ok} error={error} />
      {data.status === 403 ? <p role="alert">Chỉ chủ (owner) xem được trang này.</p> : null}
      {data.status !== 200 && data.status !== 403 ? <p role="alert">Không tải được (mã {data.status}).</p> : null}
      {body ? (
        <>
          <p>App của từng phòng ban (ví dụ app marketing) gửi việc đang chờ sang ONE. Mỗi việc thành một Việc có người phụ trách và hạn. Việc cần chủ quyết giao cho chủ, việc khác giao nhân viên phòng đó đang ít việc nhất. Việc làm xong trong app thì ONE tự đóng. ONE chỉ nhận tiêu đề và link, không nhận nội dung của khách.</p>
          {apps.length === 0 ? <p className="empty">Chưa kết nối app nào.</p> : (
            <table>
              <thead><tr><th>App</th><th>Quyền</th><th>Việc đang mở</th><th>Dùng lần cuối</th><th></th></tr></thead>
              <tbody>
                {apps.map((a) => (
                  <tr key={a.id}>
                    <td>{text(a.name)}<br /><small>{text(a.department_name)} · {text(a.base_url)} · khóa …{text(a.key_hint)}</small></td>
                    <td>{(Array.isArray(a.scopes) ? a.scopes : []).filter((s) => Object.hasOwn(SCOPES, s)).map((s) => <div key={s}><small>{SCOPES[s]}</small></div>)}</td>
                    <td>{Number(a.open_tasks) || 0}</td>
                    <td>{a.status === "revoked" ? `Đã ngắt ${vnDateTime(a.revoked_at)}` : vnDateTime(a.last_used_at) || "Chưa dùng"}</td>
                    <td>{a.status === "active" ? (<>
                      <details>
                        <summary>Đổi quyền</summary>
                        <form method="post" action="/actions/apps">
                          <input type="hidden" name="op" value="scopes" />
                          <input type="hidden" name="app_id" value={a.id} />
                          {Object.entries(SCOPES).map(([k, v]) => <label key={k} style={{ display: "block" }}><input type="checkbox" name="scopes" value={k} defaultChecked={Array.isArray(a.scopes) && a.scopes.includes(k)} /> {v}</label>)}
                          <button type="submit">Lưu quyền</button> <small>Khóa giữ nguyên.</small>
                        </form>
                      </details>
                      {Array.isArray(a.scopes) && a.scopes.includes("messages.send") ? (
                        <details open={!a.customer_source_id}>
                          <summary>Nguồn khách {a.customer_source_id ? "" : "(chưa chọn: chưa gửi Zalo được)"}</summary>
                          <form method="post" action="/actions/apps">
                            <input type="hidden" name="op" value="customer_source" />
                            <input type="hidden" name="app_id" value={a.id} />
                            <p><small>Nguồn dữ liệu có mã khách trùng mã trong app này. Tin Gửi qua Zalo chỉ đi tới khách của nguồn này, để không gửi nhầm người trùng mã ở nguồn khác.</small></p>
                            <select name="source_id" defaultValue={a.customer_source_id || ""} aria-label="Nguồn khách của app">
                              <option value="">Chưa chọn</option>
                              {sources.map((x) => <option key={x.id} value={x.id}>{text(x.name)}</option>)}
                            </select>
                            <button type="submit">Lưu nguồn khách</button>
                          </form>
                        </details>
                      ) : null}
                      <details>
                        <summary>Ngắt app</summary>
                        <form method="post" action="/actions/apps">
                          <input type="hidden" name="op" value="revoke" />
                          <input type="hidden" name="app_id" value={a.id} />
                          <p><small>Khóa hết hiệu lực ngay, không bật lại được. Việc đang mở của app này bị hủy.</small></p>
                          <button type="submit">Ngắt app này</button>
                        </form>
                      </details>
                    </>) : null}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          <section>
            <h2>Kết nối app mới</h2>
            <form method="post" action="/downloads/app-key" className="my-act">
              <input type="hidden" name="op" value="create" />
              <p><label>Tên app <input name="name" required maxLength={80} placeholder="App marketing" /></label></p>
              <p><label>Phòng ban <select name="department" defaultValue="marketing">{departments.map((d) => <option key={d.key} value={d.key}>{text(d.name)}</option>)}</select></label></p>
              <p><label>Địa chỉ web của app <input name="base_url" type="url" required maxLength={200} size={40} placeholder="https://marketing.example.com" /></label></p>
              <fieldset>
                <legend>Quyền</legend>
                {Object.entries(SCOPES).map(([k, v]) => <label key={k} style={{ display: "block" }}><input type="checkbox" name="scopes" value={k} defaultChecked={!OFF_BY_DEFAULT.includes(k)} /> {v}</label>)}
              </fieldset>
              <p><button type="submit">Kết nối và tạo khóa</button> <small>Khóa chỉ hiện một lần trên trang kế tiếp. Chép ngay vào cấu hình của app.</small></p>
            </form>
          </section>
        </>
      ) : null}
    </main>
  );
}

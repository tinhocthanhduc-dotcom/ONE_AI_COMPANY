import { isUuid } from "../lib/api.mjs";
import { STATUS, figure, vnd } from "../lib/goals.mjs";
import { vnToday } from "../lib/forms.mjs";
import { Nav, Notice } from "../lib/messages.js";
import { PageHead } from "../lib/PageParts.js";
import { text } from "../lib/report.mjs";
import { load } from "../lib/session.js";
import { ACCOUNT_ROLES, MIN_PASSWORD, NOT_MEASURED, TARGET_SOURCE } from "../lib/staff.mjs";

export const dynamic = "force-dynamic";

const ROLE = { owner: "Chủ", admin: "Quản lý", operator: "Nhân viên" };

// ONE-081 (ADR-0007 D7): members who take cases, their department, skills and load. Admin edits profiles;
// staff KPIs (personal data of employees) are shown to the owner only.
// ONE-106: the owner adds staff accounts, locks/unlocks them and sets a new password; admin+ gives every open case
// that has nobody to the lightest-loaded person of its department.
function PasswordFields() {
  return (
    <>
      <label>Mật khẩu ban đầu <input type="password" name="password" required minLength={MIN_PASSWORD} maxLength={1024} autoComplete="new-password" /></label>{" "}
      <label>Nhập lại <input type="password" name="password2" required minLength={MIN_PASSWORD} maxLength={1024} autoComplete="new-password" /></label>
    </>
  );
}

// ONE-120: each person's monthly targets (CEO split of the sales targets, or set by the owner) and actuals.
function PersonTargets({ plan, people, month }) {
  const code = plan?.status;
  return (
    <>
      <section>
        <h2>Chỉ tiêu tháng {month.slice(5)}/{month.slice(0, 4)} của từng người <small>(chỉ chủ xem)</small></h2>
        {code !== 200 ? <p role="alert">Không tải được chỉ tiêu (mã {code}).</p> : (
          <>
            <p><small>Nút «CEO chia» ở trang <a href={`/goals?month=${month}`}>Mục tiêu & KPI</a> chia chỉ tiêu phòng Bán hàng cho từng người của phòng: theo sức chứa, và khi đơn có mã người bán thì 50% theo doanh số 3 tháng trước + 50% theo sức chứa. Số anh/chị tự đặt cho ai được giữ, phần còn lại chia cho người khác. Doanh số từng người tính theo mã người bán trên đơn{plan.body?.seller_data ? "" : " (nguồn đơn hiện chưa có cột người bán nên chưa đo được)"}. Tiền thu qua Việc chỉ do chủ đặt chỉ tiêu.</small></p>
            {people.length === 0 ? <p className="empty">Chưa có ai để đặt chỉ tiêu.</p> : people.map((p) => (
              <section key={p.user_id}>
                <h3>{text(p.name)} <small>{p.department_name ? text(p.department_name) : "chưa gắn phòng"}{typeof p.seller_code === "string" ? ` · mã ${text(p.seller_code)}` : ""}{p.active ? "" : " · đã khóa"}</small></h3>
                <table>
                  <thead><tr><th>Chỉ tiêu</th><th className="num">Mức</th><th className="num">Thực tế</th><th className="num">Dự phóng</th><th>Trạng thái</th><th>Chủ đặt</th></tr></thead>
                  <tbody>
                    {(Array.isArray(p.items) ? p.items : []).filter((i) => typeof i?.key === "string").map((i) => (
                      <tr key={i.key}>
                        <td>{text(i.title)}</td>
                        <td className="num">{figure(i.unit, i.target)}{i.source ? <><br /><small>{TARGET_SOURCE[i.source] || ""}</small></> : null}</td>
                        <td className="num">{i.reason ? <small>{NOT_MEASURED[i.reason] || ""}</small> : figure(i.unit, i.actual)}</td>
                        <td className="num">{figure(i.unit, i.projected)}</td>
                        <td>{i.status === "behind" ? <strong>{STATUS.behind}</strong> : STATUS[i.status] || ""}{Number.isInteger(i.percent) ? ` (${i.percent}%)` : ""}</td>
                        <td>
                          <form method="post" action="/actions/staff">
                            <input type="hidden" name="action" value="target" /><input type="hidden" name="month" value={month} />
                            <input type="hidden" name="user_id" value={p.user_id} /><input type="hidden" name="key" value={i.key} />
                            <input name="target" inputMode="numeric" required size={12} aria-label={`Chỉ tiêu ${text(i.title)} của ${text(p.name)}`} />{" "}
                            <button type="submit" className="btn-quiet">Đặt</button>
                          </form>
                          {i.source === "owner" ? (
                            <form method="post" action="/actions/staff">
                              <input type="hidden" name="action" value="target_reset" /><input type="hidden" name="month" value={month} />
                              <input type="hidden" name="user_id" value={p.user_id} /><input type="hidden" name="key" value={i.key} />
                              <button type="submit" className="btn-quiet">{i.split ? "Trả về CEO chia" : "Bỏ chỉ tiêu"}</button>
                            </form>
                          ) : null}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </section>
            ))}
          </>
        )}
      </section>
    </>
  );
}

export default async function Staff({ searchParams }) {
  const { ok, error } = await searchParams;
  const me = await load("/me");
  const owner = me.body?.role === "owner";
  const data = await load("/org/staff");
  const month = vnToday().slice(0, 7);
  const kpi = owner ? await load(`/org/staff/kpi/${month}`) : null;
  const plan = owner ? await load(`/org/staff/targets/${month}`) : null;
  const planned = plan?.status === 200 && Array.isArray(plan.body?.people) ? plan.body.people.filter((p) => isUuid(p?.user_id)) : [];
  const body = data.status === 200 && data.body && typeof data.body === "object" ? data.body : {};
  const people = Array.isArray(body.staff) ? body.staff.filter((p) => isUuid(p?.user_id)) : [];
  const departments = Array.isArray(body.departments) ? body.departments.filter((d) => typeof d?.key === "string") : [];
  const unassigned = Array.isArray(body.unassigned) ? body.unassigned.filter((u) => typeof u?.department === "string") : [];
  const waiting = unassigned.reduce((n, u) => n + (Number(u.count) || 0), 0);
  const rows = kpi?.status === 200 && Array.isArray(kpi.body?.staff) ? kpi.body.staff.filter((r) => isUuid(r?.user_id)) : [];
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <PageHead title="Nhân viên" intro="Tài khoản nhân viên, phòng, sức chứa Việc và kết quả từng người." />
      <Notice ok={ok} error={error} />
      {data.status === 403 ? <p role="alert">Chỉ admin/owner xem được trang này.</p> : null}
      {data.status !== 200 && data.status !== 403 ? <p role="alert">Không tải được (mã {data.status}).</p> : null}
      {data.status === 200 ? (
        <>
          <p><small>Gắn phòng và kỹ năng cho từng người để giao Việc «tự chọn theo phòng»: hệ thống chọn người của phòng đang ít việc nhất, chưa vượt sức chứa.{owner ? " Thêm, khóa tài khoản và đặt lại mật khẩu ở đây; mọi thao tác được ghi nhật ký." : " Chỉ chủ (owner) thêm hoặc khóa tài khoản."}</small></p>
          {people.length === 0 ? <p className="empty">Chưa có thành viên nào nhận việc được.</p> : (
            <table>
              <thead><tr><th>Người</th><th>Phòng · kỹ năng · sức chứa</th><th className="num">Việc mở</th><th className="num">Quá hạn</th>{owner ? <th>Tài khoản</th> : null}</tr></thead>
              <tbody>
                {people.map((p) => (
                  <tr key={p.user_id}>
                    <td>{text(p.name)}<br /><small>{ROLE[p.role] || text(p.role)}{p.active ? "" : " · đã khóa"}{owner && typeof p.email === "string" ? <><br />{text(p.email)}</> : null}</small></td>
                    <td>
                      <form method="post" action="/actions/staff">
                        <input type="hidden" name="action" value="profile" />
                        <input type="hidden" name="user_id" value={p.user_id} />
                        <select name="department" defaultValue={p.department || ""} required aria-label={`Phòng của ${text(p.name)}`}>
                          <option value="" disabled>Chọn phòng</option>
                          {departments.map((d) => <option key={d.key} value={d.key}>{text(d.name)}</option>)}
                        </select>{" "}
                        <input name="skills" defaultValue={(p.skills || []).map(text).join(", ")} size={24} placeholder="Kỹ năng, cách nhau dấu phẩy" aria-label="Kỹ năng" />{" "}
                        <input name="capacity" type="number" min={1} max={100} defaultValue={Number(p.capacity) || 10} style={{ width: "5em" }} aria-label="Số việc mở tối đa" />{" "}
                        <input name="seller_code" defaultValue={typeof p.seller_code === "string" ? p.seller_code : ""} maxLength={100} size={10} placeholder="Mã người bán" aria-label="Mã người bán trong phần mềm bán hàng" />{" "}
                        <button type="submit" className="btn-quiet">Lưu</button>
                      </form>
                    </td>
                    <td className="num">{Number(p.open_cases) || 0}</td>
                    <td className="num">{Number(p.overdue_cases) || 0}</td>
                    {owner ? (
                      <td>
                        {Object.hasOwn(ACCOUNT_ROLES, p.role) && p.user_id !== me.body?.user_id ? (
                          <>
                            <form method="post" action="/actions/staff">
                              <input type="hidden" name="user_id" value={p.user_id} />
                              <input type="hidden" name="action" value={p.active ? "lock" : "unlock"} />
                              <button type="submit" className="btn-quiet">{p.active ? "Khóa" : "Mở khóa"}</button>
                            </form>
                            <details>
                              <summary>Đặt mật khẩu mới</summary>
                              <form method="post" action="/actions/staff">
                                <input type="hidden" name="user_id" value={p.user_id} />
                                <input type="hidden" name="action" value="password" />
                                <p><PasswordFields /></p>
                                <button type="submit" className="btn-quiet">Lưu mật khẩu</button>
                              </form>
                            </details>
                          </>
                        ) : <small>—</small>}
                      </td>
                    ) : null}
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          <section>
            <h2>Việc chưa có người phụ trách</h2>
            {waiting === 0 ? <p className="empty">Không có Việc đang mở nào thiếu người.</p> : (
              <>
                <p>{waiting} Việc đang mở chưa giao cho ai: {unassigned.map((u) => `${text(u.department_name)} ${Number(u.count) || 0}`).join(" · ")}.</p>
                <form method="post" action="/actions/staff">
                  <input type="hidden" name="action" value="assign_open" />
                  <button type="submit">Giao tự động theo phòng</button>
                </form>
                <p><small>Mỗi Việc vào người của đúng phòng đang ít việc nhất, chưa vượt sức chứa (tối đa 200 Việc mỗi lần). Phòng chưa có nhân viên thì Việc vẫn để trống. Nhân viên thấy việc ở trang «Việc của tôi».</small></p>
              </>
            )}
            {owner ? (
              <form method="post" action="/actions/staff">
                <fieldset>
                  <legend>Thêm nhân viên</legend>
                  <input type="hidden" name="action" value="add" />
                  <p><label>Họ tên <input name="name" required maxLength={200} size={28} /></label>{" "}
                    <label>Email đăng nhập <input type="email" name="email" required maxLength={254} size={28} autoComplete="off" /></label></p>
                  <p><label>Phòng <select name="department" defaultValue="">
                    <option value="">Chưa gắn phòng</option>
                    {departments.map((d) => <option key={d.key} value={d.key}>{text(d.name)}</option>)}
                  </select></label>{" "}
                    <label>Vai trò <select name="role" defaultValue="operator">
                      {Object.entries(ACCOUNT_ROLES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
                    </select></label></p>
                  <p><PasswordFields /></p>
                  <p><small>Nhân viên chỉ thấy «Việc của tôi». Quản lý xem thêm báo cáo, giao Việc, sửa hồ sơ nhân viên. Không tạo được tài khoản Chủ từ đây. Mật khẩu từ {MIN_PASSWORD} ký tự; gửi cho nhân viên qua kênh riêng, khi cần thì đặt mật khẩu mới ở bảng trên.</small></p>
                  <button type="submit">Tạo tài khoản</button>
                </fieldset>
              </form>
            ) : null}
            {owner ? <PersonTargets plan={plan} people={planned} month={month} /> : null}
            {owner ? (
              <>
                <h2>KPI nhân viên tháng {month.slice(5)}/{month.slice(0, 4)} <small>(chỉ chủ xem)</small></h2>
                {kpi?.status !== 200 ? <p role="alert">Không tải được KPI (mã {kpi?.status}).</p> : (
                  <table>
                    <thead><tr><th>Người</th><th className="num">Bước đã xong</th><th className="num">Đúng hạn</th><th className="num">Trả lại</th><th className="num">Tiền đã thu</th></tr></thead>
                    <tbody>
                      {rows.map((r) => (
                        <tr key={r.user_id}>
                          <td>{text(r.name)}</td>
                          <td className="num">{Number(r.finished) || 0}</td>
                          <td className="num">{Number.isInteger(r.on_time_percent) ? `${r.on_time_percent}%` : "—"}</td>
                          <td className="num">{Number(r.declined) || 0}</td>
                          <td className="num">{vnd(r.collected_minor)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
                <p><small>Số liệu tính từ dòng thời gian của Việc. Tiền đã thu: Việc thu nợ tính theo số đã trả trong dữ liệu khi khoản nợ thu xong; Việc giao tay tính số người làm ghi, sau khi người giao nghiệm thu. Agent không đánh giá, khen hay phạt nhân viên; đó là việc của chủ.</small></p>
              </>
            ) : null}
          </section>
        </>
      ) : null}
    </main>
  );
}

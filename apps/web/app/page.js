import Link from "next/link";
import { cookies } from "next/headers";
import { apiOnline } from "./health.mjs";
import { SESSION_COOKIE, isUuid } from "./lib/api.mjs";
import { FLAG_LABELS } from "./lib/board.mjs";
import { healthAlert } from "./lib/health.mjs";
import { BRAND_NAME } from "./lib/brand.mjs";
import { commandCenter, departmentRows, doneLine, goalView, needRows, requestRows, stateTiles } from "./lib/command.mjs";
import { TASK_STATES, approvalLine, budgetPercent, greeting, vnDateLine, vnShort } from "./lib/home.mjs";
import { MoneyCards } from "./lib/MoneyCards.js";
import { Nav, Notice } from "./lib/messages.js";
import { moneyCards } from "./lib/money.mjs";
import { formatVnd, text } from "./lib/report.mjs";
import { load } from "./lib/session.js";
export const dynamic = "force-dynamic";

// Signed out: the API status page (compose healthcheck and CI read it). Signed in: "Hôm nay" (ONE-075).
export default async function Home({ searchParams }) {
  if (!(await cookies()).get(SESSION_COOKIE)?.value) {
    const online = await apiOnline(process.env.API_URL || "http://localhost:8000");
    return <main><h1>{BRAND_NAME}</h1><p>API: {online ? "Đang phản hồi" : "Không kết nối được hoặc phản hồi không hợp lệ"}</p><p>Trạng thái tại thời điểm tải trang. Health chỉ kiểm tra tiến trình API, không kiểm tra cơ sở dữ liệu.</p><p><Link href="/login" className="btn">Đăng nhập</Link></p></main>;
  }
  return <Today notice={await searchParams} />;
}

async function Today({ notice }) {
  const me = await load("/me");
  const role = me.body?.role;
  const admin = role === "admin" || role === "owner";
  const canGive = admin || role === "operator"; // POST /org/tasks is operator+
  const [pending, tasks, board, brief, center, money] = await Promise.all([
    load("/org/approvals?status=pending&limit=100"),
    load("/org/tasks?limit=8&order=desc"),
    admin ? load("/org/board/weekly") : Promise.resolve(null),
    admin ? load("/org/briefs?kind=morning") : Promise.resolve(null), // ONE-082
    admin ? load("/org/command-center") : Promise.resolve(null), // ONE-185 CEO Command Center
    role === "owner" ? load("/org/money-cards") : Promise.resolve(null), // ONE-210
  ]);
  const cc = commandCenter(center);
  const needs = needRows(cc);
  const alert = healthAlert(cc?.health); // ONE-217
  const depts = departmentRows(cc);
  const goal = goalView(cc);
  const reqs = requestRows(cc);
  const morning = brief?.status === 200 && brief.body?.brief && typeof brief.body.brief === "object" ? brief.body.brief : null;
  const briefActions = Array.isArray(morning?.next_actions) ? morning.next_actions.slice(0, 5) : [];
  const approvals = pending.status === 200 && Array.isArray(pending.body) ? pending.body.filter((r) => isUuid(r?.id)) : null;
  const recent = tasks.status === 200 && Array.isArray(tasks.body) ? tasks.body.filter((t) => isUuid(t?.id)) : null;
  const b = board?.status === 200 && board.body && typeof board.body === "object" ? board.body : null;
  const flags = Array.isArray(b?.flags) ? b.flags.slice(0, 8) : [];
  const actions = Array.isArray(b?.next_actions) ? b.next_actions.slice(0, 3) : [];
  const percent = budgetPercent(b);
  return (
    <main>
      <Nav role={role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <div className="page-head">
        <div>
          <p className="page-date">{vnDateLine()}</p>
          <h1>{greeting(approvals?.length)}</h1>
        </div>
        <div className="page-actions">
          {role === "owner" ? <Link href="/morning" className="btn">Duyệt buổi sáng</Link> : null}
          {canGive ? <Link href="/tasks/new" className="btn btn-quiet">Giao việc mới</Link> : null}
        </div>
      </div>
      <Notice ok={notice?.ok} error={notice?.error} />
      {alert ? (
        <div role="alert">
          <strong>Hệ thống có vấn đề</strong>
          <ul>{alert.lines.map((l, i) => <li key={i}>{l}</li>)}</ul>
          <Link href="/health">{alert.more ? `Xem thêm ${alert.more} vấn đề` : "Xem Sức khỏe hệ thống"}</Link>
        </div>
      ) : null}

      {money ? <MoneyCards cards={moneyCards(money)} status={money.status} /> : null}

      {admin ? (
        cc ? (
          <>
            <section className="facts" aria-label="Toàn bộ việc của công ty">
              {stateTiles(cc).map((t) => (
                <Link key={t.key} href={t.href} className="fact">
                  <span className="fact-label">{t.label}</span>
                  <span className={t.tone ? `fact-value ${t.tone}` : "fact-value"}>{t.value ?? "–"}</span>
                  <span className="fact-note">{t.note}</span>
                </Link>
              ))}
            </section>
            <p className="row-meta">{doneLine(cc)} · <Link href="/cases?view=done_month">Xem việc đã xong</Link></p>
          </>
        ) : <p role="alert">Không tải được bảng điều hành (mã {center?.status}).</p>
      ) : null}

      {admin && cc ? (
        <div className="home-cols">
          <section className="panel home-main" aria-labelledby="h-needs">
            <div className="panel-head"><h2 id="h-needs">Cần anh/chị xử lý</h2><Link href="/requests">Yêu cầu giao phòng ban</Link></div>
            <p className="row-meta">{approvals ? approvals.length : "–"} việc chờ duyệt · {Number.isInteger(cc.needs_you_total) ? cc.needs_you_total : "–"} Việc chờ chủ hoặc chờ nghiệm thu · {reqs.total} yêu cầu chờ nghiệm thu</p>
            {needs.length === 0 && reqs.rows.length === 0 ? <p className="empty">Không có Việc nào chờ anh/chị. Việc chạy tốt hệ thống tự theo dõi.</p> : (
              <ul className="rows">
                {reqs.rows.map((q) => (
                  <li key={q.id} className="row">
                    <div className="row-text">
                      <span className="row-meta">Yêu cầu giao phòng ban · đã xong hết, chờ nghiệm thu</span>
                      <Link href={`/requests/${q.id}`} className="row-title">{q.title}</Link>
                    </div>
                    <Link href={`/requests/${q.id}`} className="btn">Nghiệm thu</Link>
                  </li>
                ))}
                {needs.map((n) => (
                  <li key={n.id} className="row">
                    <div className="row-text">
                      <span className="row-meta">{n.state}{n.meta ? ` · ${n.meta}` : ""}{n.overdue ? " · quá hạn" : ""}</span>
                      <Link href={`/cases/${n.id}`} className="row-title">{n.title}</Link>
                    </div>
                    <Link href={`/cases/${n.id}`} className={n.danger ? "btn" : "btn btn-quiet"}>Mở</Link>
                  </li>
                ))}
              </ul>
            )}
          </section>
          <div className="home-side">
            <section className="panel" aria-labelledby="h-goal">
              <div className="panel-head"><h2 id="h-goal">Mục tiêu tháng {goal?.month ? goal.month.slice(5, 7) : ""}</h2><Link href="/goals">Mục tiêu & KPI</Link></div>
              {!goal ? <p className="empty">Không tải được mục tiêu.</p> : (
                <>
                  {goal.hasGoal ? (
                    <>
                      <p><strong>{goal.revenue}</strong> / {goal.target} doanh thu{goal.percent !== null ? ` · đạt ${goal.percent}%` : ""}</p>
                      {goal.percent !== null ? <span className="meter" aria-hidden="true"><span style={{ width: `${Math.min(goal.percent, 100)}%` }} className={goal.behindGoal ? "meter-bar warn" : "meter-bar"} /></span> : null}
                      {goal.projected ? <p className="row-meta">Ước cả tháng {goal.projected}{goal.behindGoal ? " · đang chậm so với mục tiêu" : ""}</p> : null}
                    </>
                  ) : <p className="empty">Doanh thu tháng này {goal.revenue}. Chưa đặt mục tiêu doanh thu: <Link href="/goals">đặt ở trang Mục tiêu</Link>.</p>}
                  <p className="row-meta">KPI đúng hướng {goal.onTrack} · chậm {goal.behindCount} · công nợ quá hạn {goal.debt}</p>
                  {goal.behind.length ? <ul className="alerts">{goal.behind.map((k) => <li key={k.key}>{k.title}{k.dept ? ` (${k.dept})` : ""}</li>)}</ul> : null}
                </>
              )}
            </section>
            <section className="panel" aria-labelledby="h-depts">
              <div className="panel-head"><h2 id="h-depts">Tiến độ theo phòng ban</h2><Link href="/cases">Tất cả việc</Link></div>
              {depts.length === 0 ? <p className="empty">Chưa có Việc nào tháng này.</p> : (
                <ul className="rows compact">
                  {depts.map((d) => (
                    <li key={d.key} className="row">
                      <div className="row-text">
                        <Link href={d.href} className="row-title">{d.name}</Link>
                        <span className="row-meta">Xong {d.done}/{d.done + d.open}{d.late ? ` · ${d.late} đang trễ` : ""}{d.exception ? ` · ${d.exception} chờ chủ` : ""}</span>
                        {d.percent !== null ? <span className="meter" aria-hidden="true"><span style={{ width: `${Math.min(d.percent, 100)}%` }} className={d.late || d.exception ? "meter-bar warn" : "meter-bar"} /></span> : null}
                      </div>
                      <span className="row-meta">{d.percent !== null ? `${d.percent}%` : "–"}</span>
                    </li>
                  ))}
                </ul>
              )}
            </section>
          </div>
        </div>
      ) : null}

      <section className="facts" aria-label="Tóm tắt">
        <Link href="/approvals" className="fact">
          <span className="fact-label">Chờ duyệt</span>
          <span className={approvals?.length ? "fact-value warn" : "fact-value"}>{approvals ? approvals.length : "–"}</span>
          <span className="fact-note">{approvals ? (admin ? "Bấm để xem và duyệt" : "Bấm để xem") : "Không tải được"}</span>
        </Link>
        {admin ? (
          <Link href="/board" className="fact">
            <span className="fact-label">Cảnh báo tuần này</span>
            <span className={flags.length ? "fact-value danger" : "fact-value"}>{b ? flags.length : "–"}</span>
            <span className="fact-note">{b ? (flags.length ? "Xem bảng tuần" : "Không có cờ nào") : "Không tải được bảng tuần"}</span>
          </Link>
        ) : null}
        {admin ? (
          <Link href="/costs" className="fact">
            <span className="fact-label">Chi phí AI tháng này</span>
            <span className="fact-value">{b ? formatVnd(b.costs?.month_spent_minor) : "–"}</span>
            {percent !== null ? <span className="meter" aria-hidden="true"><span style={{ width: `${Math.min(percent, 100)}%` }} className={percent >= 80 ? "meter-bar warn" : "meter-bar"} /></span> : null}
            <span className="fact-note">{percent !== null ? `Đã dùng ${percent}% hạn mức tháng` : "Chưa có hạn mức tháng"}</span>
          </Link>
        ) : null}
        <Link href="/tasks" className="fact">
          <span className="fact-label">{admin ? "Agent xong trong 7 ngày" : `Đã xong trong ${recent ? recent.length : 0} việc gần nhất`}</span>
          <span className="fact-value">{admin ? (b && Number.isInteger(b.agents?.done) ? b.agents.done : "–") : recent ? recent.filter((t) => t.state === "done").length : "–"}</span>
          <span className="fact-note">{admin && b && Number.isInteger(b.agents?.failed) && b.agents.failed > 0 ? `${b.agents.failed} lượt lỗi` : "Xem việc đã giao"}</span>
        </Link>
      </section>

      <div className="home-cols">
        <section className="panel home-main" aria-labelledby="h-approvals">
          <div className="panel-head"><h2 id="h-approvals">Việc chờ duyệt</h2><Link href="/approvals">Xem tất cả</Link></div>
          {approvals === null ? <p role="alert">Không tải được danh sách chờ duyệt (mã {pending.status}).</p> : null}
          {approvals?.length === 0 ? <p className="empty">Không có việc nào chờ duyệt. Agent soạn xong sẽ hiện ở đây.</p> : null}
          <ul className="rows">
            {(approvals || []).slice(0, 5).map((r) => {
              const a = approvalLine(r);
              return (
                <li key={r.id} className="row">
                  <div className="row-text">
                    <span className="row-meta">{a.kind}{vnShort(r.created_at) ? ` · ${vnShort(r.created_at)}` : ""}</span>
                    <span className="row-title">{a.title}</span>
                    {a.to ? <span className="row-meta">Gửi tới {a.to}</span> : null}
                  </div>
                  <Link href={`/approvals#${r.id}`} className={admin ? "btn" : "btn btn-quiet"}>{admin ? "Xem và duyệt" : "Xem"}</Link>
                </li>
              );
            })}
          </ul>
        </section>

        <div className="home-side">
          {admin ? (
            <section className="panel" aria-labelledby="h-brief">
              <div className="panel-head"><h2 id="h-brief">Bản tin sáng</h2><Link href="/brief">Xem đủ</Link></div>
              {!morning ? <p className="empty">Chưa có bản tin. Hệ thống lập lúc 07:45 mỗi ngày.</p> : briefActions.length === 0 ? <p className="empty">Bản tin {text(morning.day)}: không có việc cần anh/chị xử lý.</p> : (
                <><p className="row-meta">Bản tin {text(morning.day)}</p><ol className="actions">{briefActions.map((a, i) => <li key={i}>{text(a?.text)}</li>)}</ol></>
              )}
            </section>
          ) : null}
          {admin ? (
            <section className="panel" aria-labelledby="h-alerts">
              <div className="panel-head"><h2 id="h-alerts">Cảnh báo</h2><Link href="/board">Bảng tuần</Link></div>
              {!b ? <p className="empty">Không tải được bảng tuần (mã {board?.status}).</p> : flags.length === 0 ? <p className="empty">Tuần này không có cờ nào.</p> : (
                <ul className="alerts">{flags.map((f) => <li key={text(f?.key)}>{FLAG_LABELS[f?.key] || text(f?.key)}</li>)}</ul>
              )}
              {actions.length ? (<><h3>Nên làm</h3><ol className="actions">{actions.map((a, i) => <li key={i}>{text(a)}</li>)}</ol></>) : null}
            </section>
          ) : null}
          <section className="panel" aria-labelledby="h-recent">
            <div className="panel-head"><h2 id="h-recent">Việc agent gần đây</h2><Link href="/tasks">Tất cả</Link></div>
            {recent === null ? <p role="alert">Không tải được (mã {tasks.status}).</p> : recent.length === 0 ? <p className="empty">Chưa giao việc nào. <Link href="/tasks/new">Giao việc đầu tiên</Link></p> : (
              <ul className="rows compact">
                {recent.map((t) => (
                  <li key={t.id} className="row">
                    <div className="row-text">
                      <Link href={`/tasks/${t.id}`} className="row-title">{text(t.title) || "(không tên)"}</Link>
                      <span className="row-meta">{TASK_STATES[t.state] || text(t.state)}{vnShort(t.created_at) ? ` · ${vnShort(t.created_at)}` : ""}</span>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </section>
        </div>
      </div>
    </main>
  );
}

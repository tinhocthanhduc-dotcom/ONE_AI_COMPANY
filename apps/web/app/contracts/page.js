import Link from "next/link";
import { isUuid } from "../lib/api.mjs";
import { ALERTS, ITEM_KINDS, ITEM_ROWS, KINDS, KIND_KEYS, STATUS, day, kindOf, statusOf, vnd } from "../lib/contracts.mjs";
import { vnToday } from "../lib/forms.mjs";
import { Nav, Notice } from "../lib/messages.js";
import { PageHead } from "../lib/PageParts.js";
import { text } from "../lib/report.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

const int = (v) => (Number.isSafeInteger(v) ? v : null);

function Hidden({ filter, op, id }) {
  return <><input type="hidden" name="op" value={op} /><input type="hidden" name="filter" value={filter} /><input type="hidden" name="contract_id" value={id} /></>;
}

function Bar({ percent, warn }) {
  const p = Math.max(0, Math.min(100, int(percent) ?? 0));
  return <span className="meter" aria-hidden="true"><span className={warn ? "meter-bar warn" : "meter-bar"} style={{ width: `${p}%` }} /></span>;
}

function Contract({ c, filter }) {
  const p = c.progress && typeof c.progress === "object" ? c.progress : {};
  const alerts = Array.isArray(p.alerts) ? p.alerts.filter((a) => Object.hasOwn(ALERTS, a)) : [];
  const items = Array.isArray(c.items) ? c.items.filter((i) => isUuid(i?.id)).slice(0, 120) : [];
  const active = c.status === "active";
  const framework = c.kind === "framework";
  return (
    <article className="approval-card" id={c.id}>
      <div className="card-meta">
        <span className="badge">{KINDS[c.kind]?.name || "Hợp đồng"}</span>
        {c.code ? <span>Số {text(c.code)}</span> : null}
        <span>{text(c.customer_name) || "Chưa ghi khách"}</span>
        {c.status !== "active" ? <span className="badge">{STATUS[c.status] || ""}</span> : null}
        {alerts.map((a) => <span key={a} className={a === "expiring" ? "badge state-warn" : "badge state-bad"}>{ALERTS[a]}</span>)}
      </div>
      <h3>{text(c.title)}</h3>
      <p>Giá trị <strong>{vnd(c.value_minor)}</strong> · từ {day(c.starts_on)}{c.ends_on ? ` đến ${day(c.ends_on)}` : ""}</p>
      {framework && int(p.actual_minor) !== null ? (
        <div>
          <p>Khách đã mua <strong>{vnd(p.actual_minor)}</strong> ({int(p.actual_percent) ?? "—"}% cam kết){int(p.expected_minor) !== null ? <> · theo thời gian lẽ ra khoảng {vnd(p.expected_minor)}</> : null}</p>
          <Bar percent={p.actual_percent} warn={alerts.includes("behind")} />
        </div>
      ) : null}
      {framework && !c.customer_id ? <p><small>Chưa nối với khách trong dữ liệu bán hàng (nhập mã khách khi tạo) nên ONE chưa cộng được đơn.</small></p> : null}
      {int(p.paid_percent) !== null ? (
        <div>
          <p>Đã thu <strong>{vnd(p.paid_minor)}</strong> · còn {vnd(p.unpaid_minor)}</p>
          <Bar percent={p.paid_percent} />
        </div>
      ) : null}
      {int(p.work_total) ? <p>Đã giao / làm {int(p.work_done) ?? 0}/{int(p.work_total)} hạng mục{int(p.overdue) ? <> · <strong>{int(p.overdue)} trễ hạn</strong></> : null}</p> : null}
      {p.next && typeof p.next === "object" ? <p>Tiếp theo: {text(p.next.title)}, hạn {day(p.next.due_on)}{int(p.next.amount_minor) ? ` (${vnd(p.next.amount_minor)})` : ""}</p> : null}
      {items.length ? (
        <details>
          <summary>Lịch giao và thu tiền ({items.length})</summary>
          <ul className="rows compact">
            {items.map((i) => (
              <li key={i.id} className="row">
                <span>{ITEM_KINDS[i.kind] || ""}: {text(i.title)}</span>
                <span>hạn {day(i.due_on)}</span>
                {int(i.amount_minor) ? <span>{vnd(i.amount_minor)}</span> : null}
                {i.done_on ? <span className="badge state-ok">Xong {day(i.done_on)}</span> : null}
                {active ? (
                  <form method="post" action="/actions/contracts" className="inline">
                    <Hidden filter={filter} op="done" id={c.id} />
                    <input type="hidden" name="item_id" value={i.id} />
                    <input type="hidden" name="done" value={i.done_on ? "0" : "1"} />
                    <button type="submit" className="btn btn-quiet">{i.done_on ? "Bỏ đánh dấu" : "Đánh dấu xong"}</button>
                  </form>
                ) : null}
              </li>
            ))}
          </ul>
        </details>
      ) : null}
      {active ? (
        <div className="contract-actions">
          {[["done", "Đã xong hợp đồng"], ["cancelled", "Hủy hợp đồng"]].map(([s, label]) => (
            <form key={s} method="post" action="/actions/contracts" className="inline">
              <Hidden filter={filter} op="status" id={c.id} />
              <input type="hidden" name="status" value={s} />
              <button type="submit" className="btn btn-quiet">{label}</button>
            </form>
          ))}
        </div>
      ) : null}
    </article>
  );
}

function NewContract({ kind, filter }) {
  const today = vnToday();
  if (!kind) {
    return (
      <section className="panel rev-block" aria-label="Thêm hợp đồng">
        <div className="panel-head"><h2>Thêm hợp đồng: chọn loại</h2></div>
        <div className="agent-grid">
          {KIND_KEYS.map((k) => (
            <Link key={k} href={`/contracts?new=1&kind=${k}`} className="agent-card">
              <span className="agent-name">{KINDS[k].name}</span>
              <span className="agent-desc">{KINDS[k].hint}</span>
            </Link>
          ))}
        </div>
      </section>
    );
  }
  const periodic = kind === "service" || kind === "rental";
  return (
    <section className="panel rev-block step2" aria-label="Thêm hợp đồng">
      <div className="panel-head"><h2>Thêm hợp đồng: {KINDS[kind].name}</h2><Link href="/contracts?new=1">Đổi loại</Link></div>
      <p><small>{KINDS[kind].hint}</small></p>
      <form method="post" action="/actions/contracts">
        <input type="hidden" name="op" value="create" />
        <input type="hidden" name="filter" value={filter} />
        <input type="hidden" name="kind" value={kind} />
        <div className="field-grid">
          <label className="field">Tên hợp đồng<input name="title" required maxLength={200} /></label>
          <label className="field">Số hợp đồng<input name="code" maxLength={50} /></label>
          <label className="field">Mã khách trong phần mềm bán hàng<input name="customer_code" maxLength={100} />{kind === "framework" ? <small>Cần có để ONE tự cộng đơn của khách.</small> : <small>Không bắt buộc.</small>}</label>
          <label className="field">Tên khách<input name="customer_name" maxLength={200} /><small>Bỏ trống thì lấy theo mã khách.</small></label>
          <label className="field">{kind === "framework" ? "Giá trị cam kết (đ)" : "Giá trị hợp đồng (đ)"}<input name="value_minor" required inputMode="numeric" placeholder="50.000.000" /></label>
          <label className="field">Ngày ký<input type="date" name="signed_on" defaultValue={today} /></label>
          <label className="field">Bắt đầu<input type="date" name="starts_on" required defaultValue={today} /></label>
          <label className="field">Hết hạn<input type="date" name="ends_on" /><small>ONE báo trước 30 ngày để gia hạn.</small></label>
        </div>
        {periodic ? (
          <div className="field-grid">
            <label className="field">Mỗi kỳ cách nhau (tháng)<input name="every_months" required inputMode="numeric" defaultValue="1" /></label>
            <label className="field">Số kỳ<input name="count" required inputMode="numeric" defaultValue="12" /><small>Giá trị chia đều cho các kỳ.</small></label>
          </div>
        ) : kind !== "framework" ? (
          <fieldset>
            <legend>Lịch giao và thu tiền (bỏ trống dòng không dùng)</legend>
            <p><small>Mỗi khoản tiền chỉ ghi một lần: ở dòng Thu tiền, hoặc ở Mốc nghiệm thu nếu thu khi nghiệm thu. Ghi cả hai chỗ thì số đã thu bị cộng đôi.</small></p>
            {Array.from({ length: ITEM_ROWS }, (_, i) => (
              <div className="field-grid" key={i}>
                <label className="field">Loại<select name={`item_kind_${i}`} defaultValue={i % 2 ? "payment" : kind === "project" ? "milestone" : "delivery"}>
                  {Object.entries(ITEM_KINDS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
                </select></label>
                <label className="field">Nội dung<input name={`item_title_${i}`} maxLength={200} placeholder={i === 0 ? "Giao đợt 1" : i === 1 ? "Thu cọc" : ""} /></label>
                <label className="field">Hạn<input type="date" name={`item_due_${i}`} /></label>
                <label className="field">Số tiền (đ)<input name={`item_amount_${i}`} inputMode="numeric" /></label>
              </div>
            ))}
          </fieldset>
        ) : null}
        <label className="field">Ghi chú<textarea name="note" maxLength={1000} rows={2} /></label>
        <div className="form-foot"><button type="submit" className="btn">Lưu hợp đồng</button><Link href="/contracts">Hủy</Link></div>
      </form>
    </section>
  );
}

// ONE-096 (owner's request 10/12/2026): contracts with customers in five common kinds; progress and alerts are
// computed by the API from the schedule and the synced orders. Admin/owner only; nothing is sent outside.
export default async function Contracts({ searchParams }) {
  const { ok, error, status: raw, new: adding, kind: rawKind } = await searchParams;
  const me = await load("/me");
  const role = me.body?.role;
  const nav = <Nav role={role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />;
  if (role !== "admin" && role !== "owner") {
    return <main>{nav}<h1>Hợp đồng</h1><p role="alert">Chỉ admin và chủ xem được hợp đồng.</p></main>;
  }
  const filter = statusOf(raw);
  const data = await load(`/org/contracts?status=${filter}`);
  const body = data.status === 200 && data.body && typeof data.body === "object" ? data.body : null;
  const rows = Array.isArray(body?.contracts) ? body.contracts.filter((c) => isUuid(c?.id)) : [];
  const counts = body?.counts || {};
  const alerts = body?.alerts || {};
  return (
    <main>
      {nav}
      <PageHead title="Hợp đồng" intro="Hợp đồng với khách: đã giao, đã thu, còn lại, việc chậm và hợp đồng sắp hết hạn.">
        {adding ? null : <Link href="/contracts?new=1" className="btn">Thêm hợp đồng</Link>}
      </PageHead>
      <Notice ok={ok} error={error} />
      {adding ? <NewContract kind={kindOf(rawKind)} filter={filter} /> : null}
      {data.status !== 200 ? <p role="alert">Không tải được (mã {data.status}).</p> : null}
      {body ? (
        <>
          <div className="facts">
            {Object.entries(ALERTS).map(([k, label]) => (
              <div className="fact" key={k}>
                <span className="fact-label">{label}</span>
                <span className="fact-value">{int(alerts[k]) ?? 0}</span>
              </div>
            ))}
          </div>
          <nav className="chips" aria-label="Lọc theo trạng thái">
            {[...Object.entries(STATUS), ["all", "Tất cả"]].map(([k, label]) => (
              <Link key={k} href={k === "active" ? "/contracts" : `/contracts?status=${k}`} className="chip" aria-current={filter === k ? "true" : undefined}>
                {label}{Object.hasOwn(STATUS, k) ? ` (${int(counts[k]) ?? 0})` : ""}
              </Link>
            ))}
          </nav>
          {rows.length === 0 ? <p className="empty-box">Chưa có hợp đồng nào ở mục này. Bấm Thêm hợp đồng để nhập hợp đồng đầu tiên.</p> : null}
          {rows.map((c) => <Contract key={c.id} c={c} filter={filter} />)}
        </>
      ) : null}
    </main>
  );
}

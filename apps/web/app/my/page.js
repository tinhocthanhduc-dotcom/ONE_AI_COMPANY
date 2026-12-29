import { isUuid } from "../lib/api.mjs";
import { appLink } from "../lib/apps.mjs";
import { ESCALATION, OUTCOMES } from "../lib/cases.mjs";
import { FLAGS, QUOTE_ROWS, money } from "../lib/quote.mjs";
import { STAGES, fromMessenger, quoteLink, quoteSummary } from "../lib/inquiries.mjs";
import { ContactForm, InquiryForm, StageForms } from "../lib/inquiryviews.js";
import { ResultForms } from "../lib/prospectviews.js";
import { AskForms } from "../lib/reviewaskviews.js";
import { Nav, Notice } from "../lib/messages.js";
import { PageHead } from "../lib/PageParts.js";
import { text } from "../lib/report.mjs";
import { orderList } from "../lib/restock.mjs";
import { load } from "../lib/session.js";
import { STATUS, figure } from "../lib/goals.mjs";
import { NOT_MEASURED, TARGET_SOURCE } from "../lib/staff.mjs";
import { vnDate, vnDateTime } from "../lib/datetime.mjs";
import { TABS, dueText, kindLabel, pageTime, pickView, shortTitle, telHref, viewHref } from "../lib/mycases.mjs";

export const dynamic = "force-dynamic";


function Act({ id, action, label, quiet, children }) {
  return (
    <form method="post" action="/actions/my" className="my-act">
      <input type="hidden" name="case_id" value={id} />
      <input type="hidden" name="action" value={action} />
      {children}
      <button type="submit" className={quiet ? "btn btn-quiet" : "btn"}>{label}</button>
    </form>
  );
}

// ONE-141: one clear action row per case. A new case shows only "Nhận việc"; once taken, the next step's
// main buttons come first and every other choice (no sale, can't reach, close with reason, give back…)
// sits under "Khác", so a card never shows a wall of equal buttons.
function CaseActions({ c, inquiry, prospect, ask }) {
  const outcomes = Array.isArray(c.staff_outcomes) ? c.staff_outcomes.filter((o) => Object.hasOwn(OUTCOMES, o)) : [];
  const main = [];
  const more = [];
  if (!c.accepted) {
    main.push(<Act key="accept" id={c.id} action="accept" label="Nhận việc" />);
  } else {
    if (c.promise) main.push(
      <details key="promise">
        <summary className="btn">Khách hứa trả</summary>
        <Act id={c.id} action="promise" label="Ghi lời hứa">
          <label>Ngày khách hứa trả <input type="date" name="promised_on" required /></label>
          <label>Số tiền hứa (nếu có) <input name="amount_minor" inputMode="numeric" placeholder="VD 800.000" /></label>
          <label>Ghi chú <input name="note" maxLength={500} /></label>
        </Act>
      </details>);
    if (c.to_quote === true) main.push(
      <details key="to_quote">
        <summary className="btn">Chuyển sang báo giá</summary>
        <Act id={c.id} action="to_quote" label="Mở Việc báo giá">
          <label>Khách cần gì <input name="note" maxLength={500} placeholder="VD máy in A3, hợp đồng mực 6 tháng" /></label>
        </Act>
      </details>);
    if (outcomes.length) {
      if (c.moves_on === true) main.push(
        <details key="called">
          <summary className="btn">Đã gọi, khách hẹn</summary>
          <Act id={c.id} action="done" label="Ghi đã gọi">
            <label>Ghi chú <input name="note" maxLength={1000} placeholder="VD khách hẹn tuần sau" /></label>
          </Act>
        </details>);
      (c.moves_on === true ? more : main).push(
        <details key="close">
          <summary className={c.moves_on === true ? "btn btn-quiet" : "btn"}>Đóng Việc (ghi lý do)</summary>
          <Act id={c.id} action="done" label="Đóng Việc">
            <label>Kết quả <select name="outcome" required>{outcomes.map((o) => <option key={o} value={o}>{OUTCOMES[o]}</option>)}</select></label>
            <label>Lý do (bắt buộc) <input name="note" required maxLength={1000} /></label>
          </Act>
        </details>);
    } else if (c.form === "quote") main.push(<QuoteForm key="quote" id={c.id} />);
    else if (c.form === "inquiry" && inquiry) {
      const link = quoteLink(inquiry.quote_link);
      const missing = !inquiry.phone && !inquiry.tax_code;
      if (link) main.push(<a key="quote" className="btn" href={link} target="_blank" rel="noopener noreferrer">Tạo báo giá</a>);
      main.push(<StageForms key="stage" id={inquiry.id} stage={inquiry.stage} back="/my" part="main" />);
      if (!inquiry.matched_at) (missing ? main : more).push(<ContactForm key="contact" id={inquiry.id} missing={missing} open={false} back="/my" />);
      more.push(<StageForms key="lost" id={inquiry.id} stage={inquiry.stage} back="/my" part="more" />);
    } else if (c.form === "prospect" && prospect) {
      main.push(<ResultForms key="main" id={prospect.id} back="/my" part="main" />);
      more.push(<ResultForms key="more" id={prospect.id} back="/my" part="more" />);
    } else if (c.form === "review_ask" && ask) {
      main.push(<AskForms key="main" id={ask.id} back="/my" part="main" />);
      more.push(<AskForms key="more" id={ask.id} back="/my" part="more" />);
    } else if (c.form === "ad_plan") main.push(<a key="ads" className="btn" href="/ads">Mở trang Quảng cáo Google</a>);
    else if (c.form === "plan") {
      // ONE-239: "Báo xong" is no approval; the API refuses it while the plan still waits.
      main.push(<a key="plan" className="btn" href="/action-plans">Xem và duyệt kế hoạch</a>);
      more.push(<Act key="plan-done" id={c.id} action="done" label="Đóng Việc (kế hoạch không còn chờ duyệt)" quiet />);
    } else if (c.form === "app") {
      if (appLink(c.app_link)) main.push(<a key="app" className="btn" href={appLink(c.app_link)} target="_blank" rel="noopener noreferrer">Mở trong app</a>);
      main.push(<span key="app-note" className="row-meta">Làm xong trong app thì Việc tự đóng</span>);
    } else if (c.level === "A") main.push(<span key="wait" className="row-meta">Đang chờ, hệ thống tự chuyển bước</span>);
    else if (!["inquiry", "prospect", "review_ask"].includes(c.form)) main.push(
      <details key="done">
        <summary className="btn">Báo xong</summary>
        <Act id={c.id} action="done" label="Xác nhận xong">
          <label>Ghi chú <input name="note" maxLength={1000} /></label>
          {c.staff_amount === true ? <label>Số tiền đã thu (nếu có) <input name="amount_minor" inputMode="numeric" placeholder="VD 450.000" /></label> : null}
        </Act>
      </details>);
    if (!c.started) more.push(<Act key="start" id={c.id} action="start" label="Đánh dấu đang làm" quiet />);
  }
  more.push(
    <details key="decline">
      <summary className="btn btn-quiet">Không làm được</summary>
      <Act id={c.id} action="decline" label="Trả lại việc" quiet>
        <label>Lý do (bắt buộc) <input name="note" required maxLength={1000} /></label>
      </Act>
    </details>);
  return (
    <div className="my-actions">
      {main}
      <details className="more">
        <summary className="btn btn-quiet">Khác</summary>
        <div className="more-list">{more}</div>
      </details>
    </div>
  );
}

// ONE-086: the latest quote of a quote case (staff see flags, never cost or margin).
function QuoteView({ quote }) {
  if (!quote || !Array.isArray(quote.lines)) return null;
  const flags = Array.isArray(quote.flags) ? quote.flags.filter((f) => Object.hasOwn(FLAGS, f)) : [];
  return (
    <div className="row-meta">
      Báo giá: {quote.lines.map((l, i) => <span key={i}>{i ? "; " : ""}{text(l.code)} {text(l.label)} × {Number(l.quantity) || 0} = {money(l.line_total_minor)}</span>)}
      {" "}· <strong>Tổng {money(quote.total_minor)}</strong>{flags.length ? ` · ${flags.map((f) => FLAGS[f]).join(", ")}` : ""}
    </div>
  );
}

// ONE-226: what the owner approved, for the person who orders and receives it.
function RestockView({ list }) {
  const v = orderList(list);
  if (!v) return null;
  return (
    <div className="row-meta">
      Nhà cung cấp: <strong>{v.supplier}</strong>{v.note ? <> · Chủ dặn: <strong>{v.note}</strong></> : null}
      <ul>{v.lines.map((l) => <li key={l.id}>{l.code} {l.label} × <strong>{l.quantity}</strong></li>)}</ul>
    </div>
  );
}

function QuoteForm({ id }) {
  return (
    <details>
      <summary className="btn">Nhập báo giá</summary>
      <Act id={id} action="quote" label="Gửi chủ duyệt">
        {Array.from({ length: QUOTE_ROWS }, (_, i) => i + 1).map((n) => (
          <fieldset key={n} className="quote-row">
            <legend>Dòng {n}</legend>
            <label>Mã sản phẩm <input name={`code_${n}`} list="quote-products" maxLength={100} required={n === 1} /></label>
            <label>Số lượng <input name={`qty_${n}`} inputMode="decimal" size={6} required={n === 1} /></label>
            <label>Đơn giá <input name={`price_${n}`} inputMode="numeric" placeholder="VD 250.000" size={12} required={n === 1} /></label>
          </fieldset>
        ))}
        <label>Ghi chú cho chủ <input name="note" maxLength={500} /></label>
      </Act>
    </details>
  );
}

// ONE-081 (ADR-0007 D7): a staff member's own cases, by deadline. Works on a phone: one card per case, big
// buttons. Only the person's own cases are shown; notifications stay inside ONE (no e-mail, no Zalo).
// ONE-120: this month's targets of the signed-in person only (set by the CEO split or by the owner).
// ONE-145: in the side column, one bar per target (done of target), then the forecast in words.
function MyTargets({ plan }) {
  const items = plan?.status === 200 && Array.isArray(plan.body?.me?.items)
    ? plan.body.me.items.filter((i) => typeof i?.key === "string" && Number.isInteger(i.target)) : [];
  if (items.length === 0) return null;
  const m = typeof plan.body.month === "string" ? plan.body.month : "";
  return (
    <section className="panel my-side-panel" aria-labelledby="my-targets">
      <h2 id="my-targets">Chỉ tiêu tháng {m.slice(5)}/{m.slice(0, 4)} của tôi</h2>
      <ul className="target-list">
        {items.map((i) => {
          const pct = Number.isInteger(i.percent) ? Math.max(0, Math.min(100, i.percent)) : 0;
          const behind = i.status === "behind";
          return (
            <li key={i.key}>
              <div className="target-row">
                <span>{text(i.title)}</span>
                <strong>{i.reason ? "—" : figure(i.unit, i.actual)} / {figure(i.unit, i.target)}</strong>
              </div>
              <div className="target-bar" aria-hidden="true"><span className={behind ? "behind" : ""} style={{ width: `${pct}%` }} /></div>
              <small className={behind ? "target-note behind" : "target-note"}>
                {i.reason ? NOT_MEASURED[i.reason] || "" : <>{behind ? <strong>{STATUS.behind}</strong> : STATUS[i.status] || ""}{Number.isInteger(i.percent) ? ` (${i.percent}%)` : ""} · dự phóng cả tháng {figure(i.unit, i.projected)}</>}
                {TARGET_SOURCE[i.source] ? ` · ${TARGET_SOURCE[i.source]}` : ""}
              </small>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

const STATE = (c) => (c.accepted ? (c.started ? "Đang làm" : "Đã nhận") : "Mới");
const one = (v) => (typeof v === "string" ? v : "");

export default async function MyCases({ searchParams }) {
  const params = await searchParams;
  const { ok, error } = params;
  const now = pageTime();
  const me = await load("/me");
  const data = await load("/org/my/cases");
  const plan = await load("/org/my/targets");
  const body = data.status === 200 && data.body && typeof data.body === "object" ? data.body : {};
  const all = Array.isArray(body.cases) ? body.cases.filter((c) => isUuid(c?.id)) : [];
  const open = all.filter((c) => c.status === "open");
  const closed = all.filter((c) => c.status !== "open");
  const counts = body.counts || {};
  // ONE-086: the price list (code, name, list price) only when a case waits for a quote.
  const quoting = open.some((c) => c.form === "quote");
  const catalogue = quoting ? await load("/org/my/products") : null;
  // ONE-098: the inquiries whose answering case is mine, with the phone to call back.
  const asked = open.some((c) => c.form === "inquiry") ? await load("/org/my/inquiries") : null;
  const inquiryOf = new Map((Array.isArray(asked?.body?.inquiries) ? asked.body.inquiries : [])
    .filter((i) => isUuid(i?.id) && isUuid(i?.case_id)).map((i) => [i.case_id, i]));
  // ONE-100: businesses to call or visit (phone, address) whose case is mine.
  const calls = open.some((c) => c.form === "prospect") ? await load("/org/my/prospects") : null;
  const prospectOf = new Map((Array.isArray(calls?.body?.prospects) ? calls.body.prospects : [])
    .filter((p) => isUuid(p?.id) && isUuid(p?.case_id)).map((p) => [p.case_id, p]));
  // ONE-101: customers to ask for a review and a referral (phone when they came through an inquiry).
  const reviews = open.some((c) => c.form === "review_ask") ? await load("/org/my/review-asks") : null;
  const askOf = new Map((Array.isArray(reviews?.body?.asks) ? reviews.body.asks : [])
    .filter((a) => isUuid(a?.id) && isUuid(a?.case_id)).map((a) => [a.case_id, a]));
  const reviewLink = typeof reviews?.body?.review_url === "string" && reviews.body.review_url.startsWith("https://") ? reviews.body.review_url : "";
  const products = Array.isArray(catalogue?.body?.products) ? catalogue.body.products.filter((p) => typeof p?.code === "string") : [];
  const view = pickView(open, one(params?.xem), one(params?.loai), now);
  const phoneLink = (p) => (telHref(p) ? <a href={telHref(p)}><strong>{text(p)}</strong></a> : <strong>{text(p) || "—"}</strong>);
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <PageHead title="Việc của tôi" intro={data.status === 200 ? `${Number(counts.open) || 0} việc đang mở · ${view.counts.now} việc cần làm ngay · ${Number(counts.new) || 0} việc mới chưa nhận` : "Việc được giao cho anh/chị, việc gấp lên đầu."} />
      <Notice ok={ok} error={error} />
      {data.status === 403 ? <p role="alert">Trang này dành cho nhân viên (operator) trở lên.</p> : null}
      {data.status !== 200 && data.status !== 403 ? <p role="alert">Không tải được (mã {data.status}).</p> : null}
      {data.status === 200 ? (
        <>
          <div className="quick-actions">
          <InquiryForm back="/my" />
          <details className="quick">
            <summary className="btn btn-quiet">Mở Việc báo giá</summary>
            <form method="post" action="/actions/my" className="my-act">
              <input type="hidden" name="action" value="open_quote" />
              <label>Khách hỏi gì <input name="title" required maxLength={200} placeholder="VD Báo giá 10 hộp mực 12A" /></label>
              <label>Mã khách trong phần mềm bán hàng (nếu có) <input name="customer_code" maxLength={100} /></label>
              <label>Ghi chú <input name="note" maxLength={1000} /></label>
              <button type="submit" className="btn">Mở Việc</button>
            </form>
          </details>
          </div>
          {products.length ? (
            <datalist id="quote-products">
              {products.map((p) => <option key={p.code} value={p.code}>{text(p.name)} · {money(p.price_minor)}</option>)}
            </datalist>
          ) : null}
          <nav className="my-tabs" aria-label="Xem việc theo hạn">
            {TABS.map((t) => (
              <a key={t.key} href={viewHref(t.key, view.kind)} className={t.key === "now" && view.counts.now ? "my-tab warn" : "my-tab"} aria-current={view.tab === t.key ? "page" : undefined}>
                <strong>{view.counts[t.key]}</strong><span>{t.label}</span><small>{t.hint}</small>
              </a>
            ))}
          </nav>
          {view.kinds.length > 1 ? (
            <nav className="chips filter" aria-label="Loại việc">
              <a className="chip" href={viewHref(view.tab, "")} aria-current={view.kind === "" ? "true" : undefined}>Tất cả loại {view.total}</a>
              {view.kinds.map((k) => (
                <a key={k.key} className="chip" href={viewHref(view.tab, k.key)} aria-current={view.kind === k.key ? "true" : undefined}>{k.label} {k.count}</a>
              ))}
            </nav>
          ) : null}
          <div className="my-layout">
            <div className="my-main">
              {open.length === 0 ? <p className="empty">Bạn chưa có việc nào. Việc mới được giao sẽ hiện ở đây.</p> : null}
              {open.length > 0 && view.groups.length === 0 ? <p className="empty">Không có việc nào ở mục này. <a href={viewHref("all", "")}>Xem tất cả việc</a></p> : null}
              {view.groups.map((g) => (
                <section key={g.key} className="my-group" aria-labelledby={`nhom-${g.key}`}>
                  <h2 id={`nhom-${g.key}`}><span className={`dot dot-${g.key}`} aria-hidden="true" />{g.title} <span className="muted">{g.cases.length}</span></h2>
                  <ul className="my-cards">
                    {g.cases.map((c) => (
                      <li key={c.id} className={g.key === "over" ? "my-card late" : "my-card"}>
                        <div className="my-card-top">
                          <span className="row-meta"><span className="kind-pill">{kindLabel(c)}</span> {c.accepted ? STATE(c) : <strong>Mới</strong>} · {text(c.department_name)} · {text(c.step_title)}{ESCALATION[c.escalation] ? ` · ${ESCALATION[c.escalation]}` : ""}</span>
                          <span className={`due due-${g.key}`}>{dueText(c, now)}</span>
                        </div>
                        <h3 className="my-card-title">{text(shortTitle(c))}</h3>
                        <QuoteView quote={c.quote} />
                        <RestockView list={c.restock} />
                        {text(c.brief) ? <p className="row-meta">{text(c.brief)}</p> : null}
                        {prospectOf.has(c.id) ? (
                          <span className="row-meta">Gọi: {phoneLink(prospectOf.get(c.id).phone)} · {text(prospectOf.get(c.id).address)} {text(prospectOf.get(c.id).district)}</span>
                        ) : null}
                        {askOf.has(c.id) ? (
                          <span className="row-meta">Khách {text(askOf.get(c.id).customer_code) || ""} · {askOf.get(c.id).phone ? <>Gọi: {phoneLink(askOf.get(c.id).phone)}</> : "tra SĐT theo mã khách trong phần mềm bán hàng"}{askOf.get(c.id).first_order ? " · đơn đầu tiên" : ""}{reviewLink ? <> · Link đánh giá: <code>{reviewLink}</code></> : null}</span>
                        ) : null}
                        {inquiryOf.has(c.id) ? (
                          <span className="row-meta">{fromMessenger(inquiryOf.get(c.id)) && !inquiryOf.get(c.id).phone ? <>Khách nhắn Fanpage: trả lời trên Messenger, xin SĐT rồi điền vào đây</> : <>Gọi: {phoneLink(inquiryOf.get(c.id).phone)}</>}{inquiryOf.get(c.id).tax_code ? ` · MST ${text(inquiryOf.get(c.id).tax_code)}` : ""} · {STAGES[inquiryOf.get(c.id).stage] || ""} · cần: {text(inquiryOf.get(c.id).need) || "—"}{inquiryOf.get(c.id).ref ? ` · mã ${text(inquiryOf.get(c.id).ref)}` : ""}{quoteSummary(inquiryOf.get(c.id).quote) ? ` · báo giá ${text(quoteSummary(inquiryOf.get(c.id).quote))}` : ""}</span>
                        ) : null}
                        <CaseActions c={c} inquiry={inquiryOf.get(c.id)} prospect={prospectOf.get(c.id)} ask={askOf.get(c.id)} />
                      </li>
                    ))}
                  </ul>
                </section>
              ))}
            </div>
            <aside className="my-side" aria-label="Chỉ tiêu và việc đã xong">
              <MyTargets plan={plan} />
              <section className="panel my-side-panel" aria-labelledby="my-done">
                <h2 id="my-done">Đã xong 7 ngày qua <span className="muted">{closed.length}</span></h2>
                {closed.length === 0 ? <p className="empty">Chưa có việc xong trong 7 ngày.</p> : (
                  <ul className="done-list">
                    {closed.map((c) => <li key={c.id}><span>{text(c.title)}</span><small>{vnDate(c.closed_at)}</small></li>)}
                  </ul>
                )}
              </section>
              <p><small>Email và số điện thoại trong ghi chú được che trước khi lưu. Không có gì gửi ra ngoài.</small></p>
            </aside>
          </div>
        </>
      ) : null}
    </main>
  );
}

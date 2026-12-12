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
import { load } from "../lib/session.js";
import { STATUS, figure } from "../lib/goals.mjs";
import { NOT_MEASURED, TARGET_SOURCE } from "../lib/staff.mjs";

export const dynamic = "force-dynamic";

function vn(value) {
  if (!value) return "";
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? "" : d.toLocaleString("vi-VN", { timeZone: "Asia/Ho_Chi_Minh", dateStyle: "short", timeStyle: "short" });
}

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
function MyTargets({ plan }) {
  const items = plan?.status === 200 && Array.isArray(plan.body?.me?.items)
    ? plan.body.me.items.filter((i) => typeof i?.key === "string" && Number.isInteger(i.target)) : [];
  if (items.length === 0) return null;
  const m = typeof plan.body.month === "string" ? plan.body.month : "";
  return (
    <section>
      <section>
        <h2>Chỉ tiêu tháng {m.slice(5)}/{m.slice(0, 4)} của tôi</h2>
        <table>
          <thead><tr><th>Chỉ tiêu</th><th className="num">Mức</th><th className="num">Đã làm</th><th className="num">Dự phóng cả tháng</th><th>Trạng thái</th></tr></thead>
          <tbody>
            {items.map((i) => (
              <tr key={i.key}>
                <td>{text(i.title)}<br /><small>{TARGET_SOURCE[i.source] || ""}</small></td>
                <td className="num">{figure(i.unit, i.target)}</td>
                <td className="num">{i.reason ? <small>{NOT_MEASURED[i.reason] || ""}</small> : figure(i.unit, i.actual)}</td>
                <td className="num">{figure(i.unit, i.projected)}</td>
                <td>{i.status === "behind" ? <strong>{STATUS.behind}</strong> : STATUS[i.status] || ""}{Number.isInteger(i.percent) ? ` (${i.percent}%)` : ""}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </section>
  );
}

export default async function MyCases({ searchParams }) {
  const { ok, error } = await searchParams;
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
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} />
      <PageHead title="Việc của tôi" intro="Việc được giao cho anh/chị, việc gấp và quá hạn lên đầu." />
      <Notice ok={ok} error={error} />
      {data.status === 403 ? <p role="alert">Trang này dành cho nhân viên (operator) trở lên.</p> : null}
      {data.status !== 200 && data.status !== 403 ? <p role="alert">Không tải được (mã {data.status}).</p> : null}
      {data.status === 200 ? <MyTargets plan={plan} /> : null}
      {data.status === 200 ? (
        <>
          <InquiryForm back="/my" />
          <details>
            <summary className="btn btn-quiet">Mở Việc báo giá</summary>
            <form method="post" action="/actions/my" className="my-act">
              <input type="hidden" name="action" value="open_quote" />
              <label>Khách hỏi gì <input name="title" required maxLength={200} placeholder="VD Báo giá 10 hộp mực 12A" /></label>
              <label>Mã khách trong phần mềm bán hàng (nếu có) <input name="customer_code" maxLength={100} /></label>
              <label>Ghi chú <input name="note" maxLength={1000} /></label>
              <button type="submit" className="btn">Mở Việc</button>
            </form>
          </details>
          {products.length ? (
            <datalist id="quote-products">
              {products.map((p) => <option key={p.code} value={p.code}>{text(p.name)} · {money(p.price_minor)}</option>)}
            </datalist>
          ) : null}
          <p>Đang có <strong>{Number(counts.open) || 0}</strong> việc · <strong>{Number(counts.new) || 0} việc mới</strong> chưa nhận · quá hạn {Number(counts.overdue) || 0}</p>
          {open.length === 0 ? <p className="empty">Bạn chưa có việc nào. Việc mới được giao sẽ hiện ở đây.</p> : (
            <ul className="rows my-cards">
              {open.map((c) => (
                <li key={c.id} className="row">
                  <div className="row-text">
                    <span className="row-meta">{c.accepted ? (c.started ? "Đang làm" : "Đã nhận") : <strong>Mới</strong>} · {text(c.department_name)} · {text(c.step_title)}</span>
                    <span className="row-title">{text(c.title)}</span>
                    <span className="row-meta">Hạn {vn(c.step_due_at) || "—"}{c.overdue ? <strong> (quá hạn)</strong> : null}{ESCALATION[c.escalation] ? ` · ${ESCALATION[c.escalation]}` : ""}</span>
                    <QuoteView quote={c.quote} />
                    {prospectOf.has(c.id) ? (
                      <span className="row-meta">Gọi: <strong>{text(prospectOf.get(c.id).phone) || "—"}</strong> · {text(prospectOf.get(c.id).address)} {text(prospectOf.get(c.id).district)}</span>
                    ) : null}
                    {askOf.has(c.id) ? (
                      <span className="row-meta">Khách {text(askOf.get(c.id).customer_code) || ""} · {askOf.get(c.id).phone ? <>Gọi: <strong>{text(askOf.get(c.id).phone)}</strong></> : "tra SĐT theo mã khách trong phần mềm bán hàng"}{askOf.get(c.id).first_order ? " · đơn đầu tiên" : ""}{reviewLink ? <> · Link đánh giá: <code>{reviewLink}</code></> : null}</span>
                    ) : null}
                    {inquiryOf.has(c.id) ? (
                      <span className="row-meta">{fromMessenger(inquiryOf.get(c.id)) && !inquiryOf.get(c.id).phone ? <>Khách nhắn Fanpage: trả lời trên Messenger, xin SĐT rồi điền vào đây</> : <>Gọi: <strong>{text(inquiryOf.get(c.id).phone) || "—"}</strong></>}{inquiryOf.get(c.id).tax_code ? ` · MST ${text(inquiryOf.get(c.id).tax_code)}` : ""} · {STAGES[inquiryOf.get(c.id).stage] || ""} · cần: {text(inquiryOf.get(c.id).need) || "—"}{inquiryOf.get(c.id).ref ? ` · mã ${text(inquiryOf.get(c.id).ref)}` : ""}{quoteSummary(inquiryOf.get(c.id).quote) ? ` · báo giá ${text(quoteSummary(inquiryOf.get(c.id).quote))}` : ""}</span>
                    ) : null}
                  </div>
                  <div className="my-actions">
                    {!c.accepted ? <Act id={c.id} action="accept" label="Nhận việc" /> : null}
                    {c.accepted && !c.started ? <Act id={c.id} action="start" label="Đang làm" quiet /> : null}
                    {c.promise ? (
                      <details>
                        <summary className="btn">Khách hứa trả</summary>
                        <Act id={c.id} action="promise" label="Ghi lời hứa">
                          <label>Ngày khách hứa trả <input type="date" name="promised_on" required /></label>
                          <label>Số tiền hứa (nếu có) <input name="amount_minor" inputMode="numeric" placeholder="VD 800.000" /></label>
                          <label>Ghi chú <input name="note" maxLength={500} /></label>
                        </Act>
                      </details>
                    ) : null}
                    {c.to_quote === true ? (
                      <details>
                        <summary className="btn">Chuyển sang báo giá</summary>
                        <Act id={c.id} action="to_quote" label="Mở Việc báo giá">
                          <label>Khách cần gì <input name="note" maxLength={500} placeholder="VD máy in A3, hợp đồng mực 6 tháng" /></label>
                        </Act>
                      </details>
                    ) : null}
                    {c.moves_on === true && Array.isArray(c.staff_outcomes) && c.staff_outcomes.length ? (
                      <details>
                        <summary className="btn btn-quiet">Đã gọi, khách hẹn</summary>
                        <Act id={c.id} action="done" label="Ghi đã gọi">
                          <label>Ghi chú <input name="note" maxLength={1000} placeholder="VD khách hẹn tuần sau" /></label>
                        </Act>
                      </details>
                    ) : null}
                    {Array.isArray(c.staff_outcomes) && c.staff_outcomes.length ? (
                      <details>
                        <summary className="btn btn-quiet">Đóng Việc (ghi lý do)</summary>
                        <Act id={c.id} action="done" label="Đóng Việc">
                          <label>Kết quả <select name="outcome" required>{c.staff_outcomes.filter((o) => Object.hasOwn(OUTCOMES, o)).map((o) => <option key={o} value={o}>{OUTCOMES[o]}</option>)}</select></label>
                          <label>Lý do (bắt buộc) <input name="note" required maxLength={1000} /></label>
                        </Act>
                      </details>
                    ) : c.form === "quote" ? <QuoteForm id={c.id} /> : c.form === "inquiry" ? (inquiryOf.has(c.id) ? <>{quoteLink(inquiryOf.get(c.id).quote_link) ? <a className="btn" href={quoteLink(inquiryOf.get(c.id).quote_link)} target="_blank" rel="noopener noreferrer">Tạo báo giá</a> : null}<StageForms id={inquiryOf.get(c.id).id} stage={inquiryOf.get(c.id).stage} back="/my" />{inquiryOf.get(c.id).matched_at ? null : <ContactForm id={inquiryOf.get(c.id).id} missing={!inquiryOf.get(c.id).phone && !inquiryOf.get(c.id).tax_code} back="/my" />}</> : null) : c.form === "prospect" ? (prospectOf.has(c.id) ? <ResultForms id={prospectOf.get(c.id).id} back="/my" /> : null) : c.form === "review_ask" ? (askOf.has(c.id) ? <AskForms id={askOf.get(c.id).id} back="/my" /> : null) : c.form === "ad_plan" ? <a className="btn" href="/ads">Mở trang Quảng cáo Google</a> : c.form === "app" ? <>{appLink(c.app_link) ? <a className="btn" href={appLink(c.app_link)} target="_blank" rel="noopener noreferrer">Mở trong app</a> : null} <span className="row-meta">Làm xong trong app thì Việc tự đóng</span></> : c.level === "A" ? <span className="row-meta">Đang chờ, hệ thống tự chuyển bước</span> : (
                      <details>
                        <summary className="btn btn-quiet">Báo xong</summary>
                        <Act id={c.id} action="done" label="Xác nhận xong">
                          <label>Ghi chú <input name="note" maxLength={1000} /></label>
                          {c.staff_amount === true ? <label>Số tiền đã thu (nếu có) <input name="amount_minor" inputMode="numeric" placeholder="VD 450.000" /></label> : null}
                        </Act>
                      </details>
                    )}
                    <details>
                      <summary className="btn btn-quiet">Không làm được</summary>
                      <Act id={c.id} action="decline" label="Trả lại việc" quiet>
                        <label>Lý do (bắt buộc) <input name="note" required maxLength={1000} /></label>
                      </Act>
                    </details>
                  </div>
                </li>
              ))}
            </ul>
          )}
          {closed.length ? (
            <>
              <section>
                <h2>Đã xong 7 ngày qua</h2>
                <ul>{closed.map((c) => <li key={c.id}>{text(c.title)} · {vn(c.closed_at)}</li>)}</ul>
              </section>
            </>
          ) : null}
          <p><small>Email và số điện thoại trong ghi chú được che trước khi lưu. Không có gì gửi ra ngoài.</small></p>
        </>
      ) : null}
    </main>
  );
}

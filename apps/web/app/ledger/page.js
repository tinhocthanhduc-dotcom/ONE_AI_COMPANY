import { Nav, Notice } from "../lib/messages.js";
import { PageHead } from "../lib/PageParts.js";
import { monthRange, vnMonthStart, vnToday } from "../lib/forms.mjs";
import { formatVnd, number, text } from "../lib/report.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

// ONE-038: ONE's own books (ADR-0004). Admin/owner read; owner writes. Records only: nothing on this
// page sends an invoice, collects or pays money.
const fmt = (v) => new Intl.NumberFormat("vi-VN").format(number(v) ?? 0);
const rows = (r) => (r?.status === 200 && Array.isArray(r.body) ? r.body.slice(0, 100) : []);
const STATUS = { draft: "Nháp", issued: "Đã phát hành", void: "Đã hủy", recorded: "Đã ghi" };
const CATEGORY = { ai: "AI", server: "Máy chủ", other: "Khác" };
const METHOD = { bank: "Chuyển khoản", cash: "Tiền mặt", other: "Khác" };
const KIND = { contribution: "Góp vốn", withdrawal: "Rút vốn" };
// ONE-051: transfers into ONE's bank account (SePay/Casso), matched by code to invoices.
const BANK_STATUS = { received: "Chờ xác nhận", matched: "Tự ghi thu", unmatched: "Chờ chủ gán", rejected: "Từ chối (nhà cung cấp không xác nhận)", assigned: "Chủ đã gán", ignored: "Bỏ qua" };
const BANK_REASON = {
  no_invoice_code: "Nội dung không có số hóa đơn", many_invoice_codes: "Nội dung có nhiều số hóa đơn",
  invoice_not_found: "Không có hóa đơn số này", invoice_not_open: "Hóa đơn chưa phát hành hoặc đã hủy",
  amount_mismatch: "Số tiền khác số còn nợ", no_owner: "Tổ chức ONE chưa có owner",
  confirm_failed: "Chưa xác nhận được với nhà cung cấp – kiểm tra app ngân hàng trước khi gán",
  confirm_mismatch: "Nhà cung cấp trả số liệu khác webhook", not_found: "Nhà cung cấp không có giao dịch này",
};

function Row({ label, children, alert }) {
  return <tr><th scope="row">{label}</th><td>{alert ? <strong role="alert">{children}</strong> : children}</td></tr>;
}

function Form({ op, children, label }) {
  return (
    <form method="post" action="/actions/ledger">
      <input type="hidden" name="op" value={op} />
      {children} <button type="submit">{label}</button>
    </form>
  );
}

function Void({ kind, id }) {
  return (
    <Form op="void" label="Hủy">
      <input type="hidden" name="kind" value={kind} />
      <input type="hidden" name="id" value={text(id)} />
      <input name="reason" required maxLength={300} placeholder="Lý do hủy" aria-label="Lý do hủy" />
    </Form>
  );
}

export default async function Ledger({ searchParams }) {
  const { month, ok, error } = await searchParams;
  const me = await load("/me");
  const role = me.body?.role;
  if (role !== "admin" && role !== "owner") {
    return (<main><Nav role={role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} /><h1>Sổ cái ONE</h1><p role="alert">Chỉ admin và owner xem được sổ cái.</p></main>);
  }
  const range = monthRange(month) || monthRange(vnMonthStart().slice(0, 7));
  const r = await load(`/org/ledger/summary?from=${range.from}&to=${range.to}`);
  if (r.status === 404) {
    return (<main><Nav role={role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} /><h1>Không tìm thấy</h1><p>Không tìm thấy trang.</p></main>);
  }
  const m = r.status === 200 && r.body && typeof r.body === "object" ? r.body : null;
  const [plans, customers, subs, invoices, payments, expenses, capital, bank] = await Promise.all(
    ["plans", "customers", "subscriptions", "invoices", "payments", "expenses", "capital", "bank-transactions"].map((p) => load(`/org/ledger/${p}`)));
  // ONE-104: last month of the customers billed by new customers (plan + approved × fee, nothing when none).
  const fees = await load("/org/ledger/new-customer-months");
  const fee = fees.status === 200 && fees.body && typeof fees.body === "object" ? fees.body : null;
  const pnl = m?.pnl || {};
  const pos = m?.position || {};
  const exp = pnl.expenses_minor || {};
  const owner = role === "owner";
  const today = vnToday();
  const openInvoices = rows(invoices).filter((i) => i.status === "issued");
  return (
    <main>
      <Nav role={role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <PageHead title="Sổ cái ONE" />
      <p>Sổ của chính ONE: gói dịch vụ, hóa đơn, thu tiền, chi phí, vốn. Số do hệ thống tính, không qua AI. <strong>Chỉ ghi sổ</strong>: ONE không tự gửi hóa đơn, không thu hay chi tiền; anh/chị làm ngoài hệ thống rồi ghi lại ở đây.</p>
      <Notice ok={ok} error={error} />
      <form method="get" action="/ledger">
        <label>Tháng <input type="month" name="month" defaultValue={range.month} /></label> <button type="submit">Xem</button>
      </form>
      {m === null ? <p role="alert">Không tải được sổ cái (mã {r.status}).</p> : (
        <>
          <section>
            <h2>Lãi lỗ tháng {range.month}</h2>
            <table><tbody>
              <Row label="Doanh thu (hóa đơn đã phát hành)">{formatVnd(pnl.revenue_minor)} ({fmt(pnl.invoices_issued)} hóa đơn)</Row>
              <Row label="Chi phí AI">{formatVnd(exp.ai)}</Row>
              <Row label="Chi phí máy chủ">{formatVnd(exp.server)}</Row>
              <Row label="Chi phí khác">{formatVnd(exp.other)}</Row>
              <Row label="Lãi / lỗ" alert={number(pnl.profit_minor) < 0}>{formatVnd(pnl.profit_minor)}</Row>
              <Row label="Đã thu trong tháng">{formatVnd(pnl.collected_minor)}</Row>
            </tbody></table>
          </section>
          <section>
            <h2>Tình hình đến cuối tháng</h2>
            <table><tbody>
              <Row label="Tiền mặt sổ sách" alert={number(pos.cash_minor) < 0}>{formatVnd(pos.cash_minor)}</Row>
              <Row label="Khách còn nợ">{formatVnd(pos.receivables_minor)}</Row>
              <Row label="Quá hạn" alert={number(pos.overdue_invoices) > 0}>{formatVnd(pos.overdue_minor)} ({fmt(pos.overdue_invoices)} hóa đơn)</Row>
              <Row label="Hóa đơn nháp chưa phát hành">{fmt(pos.invoices_draft)}</Row>
              <Row label="Doanh thu định kỳ tháng (MRR)">{formatVnd(pos.mrr_minor)} ({fmt(pos.active_subscriptions)} gói đang dùng)</Row>
              <Row label="Vốn góp / đã rút">{formatVnd(pos.contributed_minor)} / {formatVnd(pos.withdrawn_minor)}</Row>
              <Row label="Lợi nhuận giữ lại">{formatVnd(pos.retained_earnings_minor)}</Row>
              <Row label="Vốn chủ sở hữu">{formatVnd(pos.equity_minor)}</Row>
            </tbody></table>
            <h3>Theo khách</h3>
            {(m.customers || []).length === 0 ? <p>Chưa có số liệu theo khách trong tháng.</p> : (
              <table>
                <thead><tr><th>Khách</th><th>Doanh thu</th><th>Đã thu</th><th>Chi phí AI</th><th>Biên đóng góp</th></tr></thead>
                <tbody>{m.customers.slice(0, 20).map((c) => (
                  <tr key={text(c.customer_id)}><td>{text(c.name)}</td><td>{formatVnd(c.revenue_minor)}</td><td>{formatVnd(c.collected_minor)}</td>
                    <td>{formatVnd(c.ai_cost_minor)}</td><td>{formatVnd(c.margin_minor)}</td></tr>
                ))}</tbody>
              </table>
            )}
          </section>
        </>
      )}

      {fee ? (
        <>
          <section>
            <h2>Phí theo khách mới tháng {text(fee.month)}</h2>
            <p>Khách dùng ONE trên hệ thống trả sau: gói tháng + {formatVnd(fee.fee_each_minor)} mỗi khách mới khách đã duyệt; tháng không có khách mới thì không thu. Hệ thống lập hóa đơn nháp khi khách duyệt xong (từ ngày 3 tháng sau).</p>
            {Array.isArray(fee.waiting) && fee.waiting.length ? (
              <p role="alert">Chờ khách duyệt danh sách: {fee.waiting.slice(0, 50).map((w) => `${text(w.customer_name)} (${text(w.month)})`).join(", ")}</p>
            ) : null}
            {Array.isArray(fee.months) && fee.months.length ? (
              <table>
                <thead><tr><th>Khách</th><th>ONE đếm</th><th>Khách bỏ</th><th>Duyệt</th><th>Tính phí</th><th>Hóa đơn</th></tr></thead>
                <tbody>{fee.months.slice(0, 100).map((f) => (
                  <tr key={text(f.subscription_id)}><td>{text(f.customer_name)}</td><td>{fmt(f.counted)}</td><td>{fmt(f.excluded)}</td><td>{fmt(f.approved)}</td><td>{fmt(f.fee_count)}</td>
                    <td>{f.invoice_id ? `${text(f.invoice_number)} · ${formatVnd(f.invoice_minor)} (${STATUS[f.invoice_status] || text(f.invoice_status)})` : "Không thu (không có khách mới)"}</td></tr>
                ))}</tbody>
              </table>
            ) : null}
          </section>
        </>
      ) : null}

      <section>
        <h2>Hóa đơn</h2>
        {owner ? (
          <>
            <Form op="invoices-from-subscriptions" label="Tạo hóa đơn nháp từ gói">
              <label>Tháng <input type="month" name="month" required defaultValue={range.month} /></label>{" "}
              <label>Ngày phát hành <input type="date" name="issue_date" required defaultValue={today} /></label>
            </Form>
            <Form op="invoice" label="Tạo hóa đơn nháp">
              <select name="customer_id" required aria-label="Khách">{rows(customers).map((c) => <option key={text(c.id)} value={text(c.id)}>{text(c.name)}</option>)}</select>{" "}
              <input name="description" required maxLength={300} placeholder="Nội dung" aria-label="Nội dung" />{" "}
              <input name="amount_minor" required inputMode="numeric" pattern="\d{1,13}" placeholder="Số tiền (đồng)" aria-label="Số tiền" />{" "}
              <label>Ngày <input type="date" name="issue_date" required defaultValue={today} /></label>{" "}
              <label>Hạn <input type="date" name="due_date" required defaultValue={today} /></label>
            </Form>
          </>
        ) : null}
        {rows(invoices).length === 0 ? <p>Chưa có hóa đơn.</p> : (
          <table>
            <thead><tr><th>Số</th><th>Khách</th><th>Nội dung</th><th>Số tiền</th><th>Đã thu</th><th>Ngày / hạn</th><th>Trạng thái</th>{owner ? <th>Thao tác</th> : null}</tr></thead>
            <tbody>{rows(invoices).map((i) => (
              <tr key={text(i.id)}>
                <td>{text(i.number)}</td><td>{text(i.customer_name)}</td><td>{text(i.description)}</td><td>{formatVnd(i.amount_minor)}</td>
                <td>{formatVnd(i.paid_minor)}</td><td>{text(i.issue_date)} / {text(i.due_date)}</td><td>{STATUS[i.status] || text(i.status)}</td>
                {owner ? (
                  <td>
                    {i.status === "draft" ? <Form op="invoice-issue" label="Đánh dấu đã phát hành"><input type="hidden" name="id" value={text(i.id)} /></Form> : null}
                    {i.status !== "void" ? <Void kind="invoices" id={i.id} /> : null}
                  </td>
                ) : null}
              </tr>
            ))}</tbody>
          </table>
        )}
      </section>

      <section>
        <h2>Thu tiền</h2>
        {owner && openInvoices.length > 0 ? (
          <Form op="payment" label="Ghi đã thu">
            <select name="invoice_id" required aria-label="Hóa đơn">{openInvoices.map((i) => <option key={text(i.id)} value={text(i.id)}>{text(i.number)}</option>)}</select>{" "}
            <input name="amount_minor" required inputMode="numeric" pattern="\d{1,13}" placeholder="Số tiền (đồng)" aria-label="Số tiền" />{" "}
            <label>Ngày nhận <input type="date" name="received_on" required defaultValue={today} /></label>{" "}
            <select name="method" aria-label="Hình thức">{Object.entries(METHOD).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select>{" "}
            <input name="reference" maxLength={100} placeholder="Mã giao dịch (tùy chọn)" aria-label="Mã giao dịch" />
          </Form>
        ) : null}
        {rows(payments).length === 0 ? <p>Chưa có khoản thu.</p> : (
          <table>
            <thead><tr><th>Hóa đơn</th><th>Số tiền</th><th>Ngày</th><th>Hình thức</th><th>Trạng thái</th>{owner ? <th>Thao tác</th> : null}</tr></thead>
            <tbody>{rows(payments).map((p) => (
              <tr key={text(p.id)}><td>{text(p.invoice_number)}</td><td>{formatVnd(p.amount_minor)}</td><td>{text(p.received_on)}</td>
                <td>{METHOD[p.method] || text(p.method)}</td><td>{STATUS[p.status] || text(p.status)}</td>
                {owner ? <td>{p.status === "recorded" ? <Void kind="payments" id={p.id} /> : null}</td> : null}</tr>
            ))}</tbody>
          </table>
        )}
      </section>

      <section>
        <h2>Tiền về tài khoản</h2>
        <p>Giao dịch chuyển khoản vào tài khoản ONE từ SePay/Casso. Hệ thống chỉ tự ghi thu khi nhà cung cấp xác nhận giao dịch, nội dung có đúng một số hóa đơn đã phát hành và số tiền bằng đúng số còn nợ; còn lại chờ anh/chị gán hoặc bỏ qua.</p>
        {rows(bank).length === 0 ? <p>Chưa có giao dịch tiền về.</p> : (
          <table>
            <thead><tr><th>Ngày</th><th>Số tiền</th><th>Nội dung</th><th>Nguồn</th><th>Trạng thái</th><th>Hóa đơn</th>{owner ? <th>Thao tác</th> : null}</tr></thead>
            <tbody>{rows(bank).map((b) => (
              <tr key={text(b.id)}><td>{text(b.occurred_on)}</td><td>{formatVnd(b.amount_minor)}</td><td>{text(b.content)}</td>
                <td>{b.provider === "casso" ? "Casso" : "SePay"} #{text(b.provider_txn_id)}</td>
                <td>{BANK_STATUS[b.status] || text(b.status)}{b.reason ? <><br /><small>{BANK_REASON[b.reason] || text(b.reason)}</small></> : null}{b.note ? <><br /><small>{text(b.note)}</small></> : null}</td>
                <td>{text(b.invoice_number)}</td>
                {owner ? <td>{b.status === "unmatched" ? (
                  <>
                    {openInvoices.length > 0 ? (
                      <Form op="bank-assign" label="Gán vào hóa đơn">
                        <input type="hidden" name="id" value={text(b.id)} />
                        <select name="invoice_id" required aria-label="Hóa đơn">{openInvoices.map((i) => <option key={text(i.id)} value={text(i.id)}>{text(i.number)} – {text(i.customer_name)}</option>)}</select>
                      </Form>
                    ) : null}
                    <Form op="bank-ignore" label="Bỏ qua">
                      <input type="hidden" name="id" value={text(b.id)} />
                      <input name="reason" required maxLength={300} placeholder="Lý do (VD: hoàn tiền)" aria-label="Lý do bỏ qua" />
                    </Form>
                  </>
                ) : null}</td> : null}</tr>
            ))}</tbody>
          </table>
        )}
      </section>

      <section>
        <h2>Chi phí</h2>
        {owner ? (
          <>
            <Form op="import-ai" label="Nhập chi phí AI tháng đã đóng">
              <label>Tháng <input type="month" name="month" required /></label>
            </Form>
            <Form op="expense" label="Ghi chi phí">
              <select name="category" aria-label="Loại">{Object.entries(CATEGORY).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select>{" "}
              <input name="amount_minor" required inputMode="numeric" pattern="\d{1,13}" placeholder="Số tiền (đồng)" aria-label="Số tiền" />{" "}
              <label>Ngày chi <input type="date" name="spent_on" required defaultValue={today} /></label>{" "}
              <input name="description" required maxLength={300} placeholder="Nội dung" aria-label="Nội dung" />
            </Form>
          </>
        ) : null}
        {rows(expenses).length === 0 ? <p>Chưa có chi phí.</p> : (
          <table>
            <thead><tr><th>Ngày</th><th>Loại</th><th>Nội dung</th><th>Số tiền</th><th>Nguồn</th><th>Trạng thái</th>{owner ? <th>Thao tác</th> : null}</tr></thead>
            <tbody>{rows(expenses).map((e) => (
              <tr key={text(e.id)}><td>{text(e.spent_on)}</td><td>{CATEGORY[e.category] || text(e.category)}</td><td>{text(e.description)}</td>
                <td>{formatVnd(e.amount_minor)}</td><td>{e.source === "cost_report" ? "Báo cáo chi phí AI" : "Nhập tay"}</td>
                <td>{STATUS[e.status] || text(e.status)}</td>
                {owner ? <td>{e.status === "recorded" ? <Void kind="expenses" id={e.id} /> : null}</td> : null}</tr>
            ))}</tbody>
          </table>
        )}
      </section>

      <section>
        <h2>Vốn</h2>
        {owner ? (
          <Form op="capital" label="Ghi vốn">
            <select name="kind" aria-label="Loại">{Object.entries(KIND).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select>{" "}
            <input name="amount_minor" required inputMode="numeric" pattern="\d{1,13}" placeholder="Số tiền (đồng)" aria-label="Số tiền" />{" "}
            <label>Ngày <input type="date" name="occurred_on" required defaultValue={today} /></label>{" "}
            <input name="note" maxLength={300} placeholder="Ghi chú" aria-label="Ghi chú" />
          </Form>
        ) : null}
        {rows(capital).length === 0 ? <p>Chưa có khoản vốn.</p> : (
          <table>
            <thead><tr><th>Ngày</th><th>Loại</th><th>Số tiền</th><th>Ghi chú</th><th>Trạng thái</th>{owner ? <th>Thao tác</th> : null}</tr></thead>
            <tbody>{rows(capital).map((k) => (
              <tr key={text(k.id)}><td>{text(k.occurred_on)}</td><td>{KIND[k.kind] || text(k.kind)}</td><td>{formatVnd(k.amount_minor)}</td>
                <td>{text(k.note)}</td><td>{STATUS[k.status] || text(k.status)}</td>
                {owner ? <td>{k.status === "recorded" ? <Void kind="capital" id={k.id} /> : null}</td> : null}</tr>
            ))}</tbody>
          </table>
        )}
      </section>

      <section>
        <h2>Gói dịch vụ và khách</h2>
        {owner ? (
          <>
            <Form op="plan" label="Thêm gói">
              <input name="code" required pattern="[A-Z0-9][A-Z0-9_\-]{0,49}" placeholder="Mã (VD: STD)" aria-label="Mã gói" />{" "}
              <input name="name" required maxLength={200} placeholder="Tên gói" aria-label="Tên gói" />{" "}
              <input name="monthly_price_minor" required inputMode="numeric" pattern="\d{1,13}" placeholder="Giá tháng (đồng)" aria-label="Giá tháng" />
            </Form>
            <Form op="customer" label="Thêm khách">
              <input name="name" required maxLength={200} placeholder="Tên khách" aria-label="Tên khách" />{" "}
              <input name="client_org_id" placeholder="ID tổ chức trên ONE (tùy chọn)" aria-label="ID tổ chức" />{" "}
              <input name="note" maxLength={500} placeholder="Ghi chú" aria-label="Ghi chú" />
            </Form>
            <Form op="subscription" label="Đăng ký gói">
              <select name="customer_id" required aria-label="Khách">{rows(customers).map((c) => <option key={text(c.id)} value={text(c.id)}>{text(c.name)}</option>)}</select>{" "}
              <select name="plan_id" required aria-label="Gói">{rows(plans).filter((p) => p.active).map((p) => <option key={text(p.id)} value={text(p.id)}>{text(p.code)} – {text(p.name)}</option>)}</select>{" "}
              <label>Từ tháng <input type="month" name="start_month" required defaultValue={range.month} /></label>
            </Form>
          </>
        ) : null}
        <table>
          <thead><tr><th>Gói</th><th>Giá tháng</th><th>Đang bán</th></tr></thead>
          <tbody>{rows(plans).map((p) => (
            <tr key={text(p.id)}><td>{text(p.code)} – {text(p.name)}</td><td>{formatVnd(p.monthly_price_minor)}</td><td>{p.active ? "Có" : "Không"}</td></tr>
          ))}</tbody>
        </table>
        <table>
          <thead><tr><th>Khách</th><th>Gói</th><th>Giá tháng</th><th>Từ</th><th>Đến</th>{owner ? <th>Thao tác</th> : null}</tr></thead>
          <tbody>{rows(subs).map((s) => (
            <tr key={text(s.id)}><td>{text(s.customer_name)}</td><td>{text(s.plan_code)}</td><td>{formatVnd(s.monthly_price_minor)}</td>
              <td>{text(s.start_month).slice(0, 7)}</td><td>{s.end_month ? text(s.end_month).slice(0, 7) : "đang dùng"}</td>
              {owner ? <td>{s.end_month ? null : (
                <Form op="subscription-end" label="Kết thúc">
                  <input type="hidden" name="id" value={text(s.id)} />
                  <input type="month" name="end_month" required aria-label="Tháng cuối" />
                </Form>
              )}</td> : null}</tr>
          ))}</tbody>
        </table>
        <p><small>Doanh thu tính theo ngày phát hành hóa đơn; tiền mặt sổ sách = vốn góp − rút + đã thu − đã chi. Dòng đã hủy không được tính. Chi phí AI lấy từ báo cáo chi phí của từng tổ chức khách đã liên kết, chỉ tháng đã kết thúc.</small></p>
      </section>
    </main>
  );
}

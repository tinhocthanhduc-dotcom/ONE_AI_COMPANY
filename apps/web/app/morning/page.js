import Link from "next/link";
import { MoneyCards } from "../lib/MoneyCards.js";
import { Nav, Notice } from "../lib/messages.js";
import { LoadError, PageHead, Panel } from "../lib/PageParts.js";
import { moneyCards } from "../lib/money.mjs";
import { morningView } from "../lib/morning.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

// ONE-222: everything waiting for the owner's yes on one page, approved several at a time.
function Section({ s }) {
  return (
    <Panel title={`${s.title} (${s.total})`}>
      <p className="row-meta">{s.note}</p>
      {s.withApp ? <p className="row-meta">{s.withApp} bài đã duyệt, đang chờ app làm.</p> : null}
      {s.items.length ? (
        <form method="post" action="/actions/morning" className="money-form morning-form">
          <input type="hidden" name="kind" value={s.kind} />
          <ul className="rows">
            {s.items.map((i) => (
              <li key={i.id} className="row">
                <input type="checkbox" name="id" value={i.id} defaultChecked={i.checked} aria-label={`Chọn: ${i.title}`} />
                <div className="row-text">
                  <Link href={i.href} className="row-title">{i.title}</Link>
                  {i.meta ? <span className="row-meta">{i.meta}</span> : null}
                  {i.body ? <span className="draft-body">{i.body}</span> : null}
                  {i.works?.length ? <ul className="money-notes">{i.works.map((w, n) => <li key={n}>{w}</li>)}</ul> : null}
                  {i.warn ? <span className="note-warn">{i.warn}</span> : null}
                  {i.open ? <a href={i.open} target="_blank" rel="noreferrer noopener">Xem bài trong app</a> : null}
                </div>
              </li>
            ))}
          </ul>
          <div className="my-actions"><button type="submit" className="btn">{s.button}</button></div>
        </form>
      ) : null}
      {s.more ? <p className="row-meta">Còn {s.more} mục nữa. <Link href={s.moreHref}>Xem tất cả</Link></p> : null}
    </Panel>
  );
}

export default async function Morning({ searchParams }) {
  const { ok, error } = await searchParams;
  const me = await load("/me");
  const owner = me.body?.role === "owner";
  const [res, money] = owner ? await Promise.all([load("/org/morning"), load("/org/money-cards")]) : [{ status: 403 }, null];
  const view = morningView(res);
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <PageHead title="Duyệt buổi sáng" intro="Mọi thứ chờ anh/chị gật đầu, gom một chỗ. Mục đã đủ thông tin được chọn sẵn; bỏ chọn mục nào thì mục đó ở lại." />
      <Notice ok={ok} error={error} />
      <LoadError status={res.status} forbidden="Chỉ chủ (owner) dùng được trang này." />
      {money ? <MoneyCards cards={moneyCards(money)} status={money.status} back="morning" /> : null}
      {view ? (
        <>
          {view.sections.map((s) => <Section key={s.kind} s={s} />)}
          {view.sections.length === 0 ? <p className="empty-box">Không có bài, việc hay yêu cầu nào chờ duyệt.</p> : null}
          {view.plans || view.others || view.exceptions ? (
            <Panel title="Cần xem từng mục">
              <ul className="money-notes">
                {view.plans ? <li><Link href="/action-plans">{view.plans} kế hoạch ONE chờ duyệt để giao cho app</Link></li> : null}
                {view.others ? <li><Link href="/approvals">{view.others} thư, bài hoặc quy tắc chờ duyệt</Link></li> : null}
                {view.exceptions ? <li><Link href="/approvals?type=exceptions">{view.exceptions} Việc chờ chủ quyết</Link></li> : null}
              </ul>
            </Panel>
          ) : null}
        </>
      ) : null}
    </main>
  );
}

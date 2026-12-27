import { Nav, Notice } from "../lib/messages.js";
import { PageHead } from "../lib/PageParts.js";
import { CHANNEL_LABELS, DAILY_CHANNELS, MAX_BROADCASTS, MAX_CTA, MAX_KEYWORD, MAX_MESSAGE, MAX_PRODUCT, MAX_TOPIC, PACE, paceOf, PLATFORMS, STATE_LABELS, postLink, statsText, validMonth, vnMonth } from "../lib/contentplan.mjs";
import { byDay, dayTitle, daysLate, GRID_HEAD, isOut, monthCells, monthRange, monthTitle, pickView, planHref, shortDay, shortTopic, TABS, toneOf, vnToday } from "../lib/contentplanview.mjs";
import { isUuid } from "../lib/api.mjs";
import { CopyButton } from "../lib/CopyButton.js";
import { formatVnd, number, text } from "../lib/report.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

// ONE-050 (ADR-0006 D5): monthly content calendar. The API builds the plan and computes every
// result; nothing on this page posts anything. Posts are prepared from Marketing reports.
// ONE-238: tabs by what needs doing, one short row per item, the edit form folded; or the month as a grid.

function searchCell(search) {
  if (!search) return "—";
  return ["days_7", "days_30"].map((key) => {
    const s = search[key];
    if (!s) return null;
    const label = key === "days_7" ? "7 ngày" : "30 ngày";
    return <div key={key}>{label}: {number(s.clicks)} nhấp / {number(s.impressions)} hiển thị{s.complete ? "" : " (chưa đủ ngày)"}</div>;
  });
}

function facebookCell(fb) {
  if (!fb) return null;
  const extra = [fb.views === null || fb.views === undefined ? null : `${number(fb.views)} lượt xem`,
    fb.clicks === null || fb.clicks === undefined ? null : `${number(fb.clicks)} nhấp`].filter(Boolean).join(" · ");
  return <div>Facebook: {number(fb.reactions)} cảm xúc · {number(fb.comments)} bình luận · {number(fb.shares)} chia sẻ{extra ? ` · ${extra}` : ""}</div>;
}

// ONE-156: a video is made outside ONE and posted by the marketing app; the app reports its figures back.
function videoCell(video, state) {
  if (!video) return state === "skipped" ? "—" : "chưa có app nhận (app Marketing đọc kế hoạch khi đồng bộ)";
  return (
    <div>
      {text(video.app_name)}: {video.reported ? `${number(video.posts)} lượt đăng · ${number(video.views)} lượt xem` : "chưa gửi số"}
    </div>
  );
}

// ONE-159: a Zalo OA post is written and posted (or broadcast) by the marketing app; the app reports its figures back.
function oaCell(oa, state) {
  if (!oa) return state === "skipped" ? "—" : "chưa có app nhận (app Marketing đọc kế hoạch khi đồng bộ)";
  return (
    <div>
      {text(oa.app_name)}: {oa.reported ? `${number(oa.posts)} bài · ${number(oa.broadcasts)} đợt broadcast` : "chưa gửi số"}
    </div>
  );
}

// ONE-214: a Google Business post is written and posted by the marketing app after the owner approves it there.
function googleCell(i) {
  if (i.state === "skipped") return "—";
  return i.app_id ? "xem ở Số liệu theo kênh" : "chưa có app nhận (app Marketing đọc kế hoạch khi đồng bộ)";
}

function resultCell(i) {
  if (i.channel === "video") return videoCell(i.video, i.state);
  if (i.channel === "zalo_oa") return oaCell(i.zalo_oa, i.state);
  if (i.channel === "google_business") return googleCell(i);
  if (i.channel === "facebook_page") return facebookCell(i.facebook) || (i.went_out_on ? "chưa có số (cần nguồn Facebook Page)" : "—");
  return searchCell(i.search);
}

const BADGE = { ok: "badge state-ok", bad: "badge state-bad", warn: "badge state-warn", late: "badge state-warn", busy: "badge state-busy" };

// What the owner can do now about an item that waits or is late; null when nothing is needed.
function NextStep({ i, late }) {
  if (i.state === "awaiting_approval" && isUuid(i.approval_id)) return <a href={`/approvals#${i.approval_id}`}>Xem và duyệt</a>;
  if (i.state === "failed" || i.state === "needs_reconciliation") return <a href="/outbound">Xem lỗi ở Thư và bài chờ gửi</a>;
  if (i.state === "rejected" || i.state === "expired") return "Soạn lại từ báo cáo Marketing, dời ngày hoặc bỏ qua.";
  if (!late) return null;
  if (i.state === "in_app") return i.channel === "video" ? "Tải video thành phẩm lên app Marketing, dời ngày hoặc bỏ qua." : "App Marketing chưa báo đã đăng: xem bài trong app, dời ngày hoặc bỏ qua.";
  if (i.state === "approved") return "Đã duyệt nhưng chưa thấy đăng: xem ở Thư và bài chờ gửi.";
  return "Chưa ai soạn: dời ngày hoặc bỏ qua.";
}

function Keep({ month, view, id }) {
  return (
    <>
      <input type="hidden" name="month" value={text(month)} />
      <input type="hidden" name="item_id" value={id} />
      <input type="hidden" name="xem" value={view.tab} />
      <input type="hidden" name="kenh" value={view.channel} />
    </>
  );
}

function EditForm({ i, id, month, view }) {
  const range = monthRange(month);
  const video = i.channel === "video";
  const daily = DAILY_CHANNELS.includes(i.channel);
  const chosen = new Set(Array.isArray(i.platforms) ? i.platforms : []);
  return (
    <form method="post" action={`/actions/content-plan-item#muc-${id}`}>
      <Keep month={month} view={view} id={id} />
      {video ? <input type="hidden" name="video" value="1" /> : null}
      {daily ? <input type="hidden" name={i.channel === "google_business" ? "google" : "oa"} value="1" /> : null}
      <div className="field-grid">
        <label className="field">Ngày đăng<input name="planned_on" type="date" min={range.first} max={range.last} defaultValue={text(i.planned_on)} required /></label>
        <label className="field">Từ khóa<input name="keyword" maxLength={MAX_KEYWORD} defaultValue={text(i.keyword)} placeholder="Để trống nếu không có" /></label>
        <label className="field wide">Chủ đề<input name="topic" maxLength={MAX_TOPIC} defaultValue={text(i.topic)} required /></label>
        {video || daily ? (
          <>
            <label className="field wide">Ý chính<textarea name="key_message" maxLength={MAX_MESSAGE} rows={2} defaultValue={text(i.key_message)} required /></label>
            <label className="field">Sản phẩm<input name="product" maxLength={MAX_PRODUCT} defaultValue={text(i.product)} /></label>
            <label className="field">Câu kêu gọi<input name="cta" maxLength={MAX_CTA} defaultValue={text(i.cta)} /></label>
          </>
        ) : null}
        {video ? (
          <fieldset className="field wide">
            <legend>Đăng lên (chọn ít nhất một)</legend>
            {Object.entries(PLATFORMS).map(([key, label]) => (
              <label key={key} className="check"><input type="checkbox" name="platforms" value={key} defaultChecked={chosen.has(key)} /> {label}</label>
            ))}
          </fieldset>
        ) : null}
        {i.channel === "zalo_oa" ? (
          <label className="check wide"><input type="checkbox" name="broadcast" value="1" defaultChecked={i.broadcast === true} /> Gửi broadcast (tối đa {MAX_BROADCASTS} bài/tháng)</label>
        ) : null}
      </div>
      <p className="plan-save"><button type="submit">Lưu thay đổi</button></p>
    </form>
  );
}

function PlanRow({ i, month, view, today, focus }) {
  const id = text(i.id);
  const late = daysLate(i, today);
  const tone = toneOf(i, today);
  const out = isOut(i);
  const skipped = i.state === "skipped";
  const orders = Number(i.orders_with_code) || 0;
  const stats = statsText(i.app_stats);
  const next = NextStep({ i, late });
  return (
    <li id={`muc-${id}`} className={skipped ? "plan-row off" : "plan-row"}>
      <div className="plan-text">
        <div className="plan-top">
          <span className="kind-pill">{CHANNEL_LABELS[i.channel] || text(i.channel)}</span>
          {i.broadcast ? <span className="kind-pill">broadcast</span> : null}
          <span className="plan-states">
            {late ? <span className="badge state-bad">Trễ {late} ngày</span> : null}
            <span className={BADGE[tone] || "badge"}>{STATE_LABELS[i.state] || text(i.state)}</span>
          </span>
        </div>
        <h3 className="plan-topic">{text(i.topic)}</h3>
        {out || stats || orders ? (
          <p className="row-meta">
            {[i.went_out_on ? `Đăng ${shortDay(i.went_out_on)}` : null, stats, orders ? `${number(orders)} đơn có mã · ${formatVnd(i.revenue_with_code_minor)}` : null].filter(Boolean).join(" · ")}
            {postLink(i.post_url) ? <> <a href={postLink(i.post_url)} target="_blank" rel="noopener noreferrer nofollow">xem bài</a></> : null}
          </p>
        ) : null}
        {next ? <p className="plan-next">{next}</p> : null}
        {focus.saved ? <p className="plan-saved" role="status">Đã lưu mục này.</p> : null}
        {focus.failed ? <p role="alert">Chưa lưu được mục này. Lý do ở đầu trang.</p> : null}
      </div>
      <div className="plan-actions">
        <details open={focus.open}>
          <summary className="btn btn-quiet">{out || skipped ? "Chi tiết" : "Chi tiết, sửa"}</summary>
          <div className="plan-detail">
            {out || skipped ? (
              <dl className="plan-facts">
                {i.product ? <div><dt>Sản phẩm</dt><dd>{text(i.product)}</dd></div> : null}
                {i.key_message ? <div><dt>Ý chính</dt><dd>{text(i.key_message)}</dd></div> : null}
                {i.keyword ? <div><dt>Từ khóa</dt><dd>{text(i.keyword)}</dd></div> : null}
                {Array.isArray(i.platforms) ? <div><dt>Đăng lên</dt><dd>{i.platforms.map((p) => PLATFORMS[p] || text(p)).join(", ")}</dd></div> : null}
              </dl>
            ) : <EditForm i={i} id={id} month={month} view={view} />}
            <dl className="plan-facts">
              <div><dt>Mã chiến dịch</dt><dd><code>{text(i.campaign)}</code></dd></div>
              <div><dt>Kết quả bài</dt><dd>{resultCell(i)}</dd></div>
              <div><dt>Đơn có mã</dt><dd>{number(orders)} đơn · {formatVnd(i.revenue_with_code_minor)}</dd></div>
            </dl>
            {i.channel === "video" && i.script_brief ? (
              <div className="plan-brief">
                <label className="field">Bản giao kịch bản (dán vào skill video)<textarea id={`brief-${id}`} readOnly rows={8} defaultValue={text(i.script_brief)} /></label>
                <CopyButton value={text(i.script_brief)} label="Sao chép bản giao" />
              </div>
            ) : null}
          </div>
        </details>
        {out ? null : (
          <form method="post" action={`/actions/content-plan-item#muc-${id}`}>
            <Keep month={month} view={view} id={id} />
            <input type="hidden" name="status" value={skipped ? "planned" : "skipped"} />
            <button type="submit" className="btn btn-quiet">{skipped ? "Khôi phục" : "Bỏ qua"}</button>
          </form>
        )}
      </div>
    </li>
  );
}

function MonthGrid({ month, view, today }) {
  return (
    <>
      <div className="plan-grid-head" aria-hidden="true">{GRID_HEAD.map((d) => <span key={d}>{d}</span>)}</div>
      <ol className="plan-grid">
        {monthCells(month, view.shown).map((cell, n) => (cell ? (
          <li key={cell.day} className={cell.items.length ? "plan-cell" : "plan-cell none"} aria-current={cell.day === today ? "date" : undefined}>
            <span className="plan-daynum"><span className="plan-dayname">{dayTitle(cell.day)}</span><span className="plan-dayshort" aria-hidden="true">{Number(cell.day.slice(8))}</span></span>
            {cell.items.map((i) => (
              <a key={text(i.id)} className={`plan-chip tone-${toneOf(i, today) || "plan"}`} title={text(i.topic)}
                href={`${planHref({ month, xem: "tat-ca", kenh: view.channel, muc: i.id })}#muc-${text(i.id)}`}>
                <strong>{CHANNEL_LABELS[i.channel] || text(i.channel)}</strong>
                <span>{shortTopic(text(i.topic))}</span>
                <span className="sr-only">{daysLate(i, today) ? "trễ, " : ""}{STATE_LABELS[i.state] || text(i.state)}</span>
              </a>
            ))}
          </li>
        ) : <li key={`x${n}`} className="plan-cell blank" aria-hidden="true" />))}
      </ol>
      <p className="plan-legend"><span className="tone-ok">Đã đăng</span><span className="tone-busy">App đã nhận hoặc đã duyệt</span><span className="tone-plan">Chưa soạn</span><span className="tone-late">Trễ hoặc chờ anh xử lý</span><span className="tone-bad">Lỗi đăng</span></p>
    </>
  );
}

const EMPTY = {
  "can-xu-ly": "Không có mục nào trễ, lỗi hay chờ duyệt.",
  "sap-dang": "Không còn mục nào sắp đăng trong tháng này.",
  "da-dang": "Chưa có bài nào đăng trong tháng này.",
  "bo-qua": "Chưa bỏ qua mục nào.",
  "tat-ca": "Chưa có mục nào.",
};

export default async function ContentPlan({ searchParams }) {
  const { ok, error, month: asked, xem, kenh, kieu, muc } = await searchParams;
  const month = validMonth(asked) ? asked : vnMonth();
  const today = vnToday();
  const me = await load("/me");
  const role = me.body?.role;
  const admin = role === "admin" || role === "owner";
  const plan = admin ? await load(`/org/content-plan?month=${month}`) : { status: 403, body: null };
  const items = plan.status === 200 && Array.isArray(plan.body?.items) ? plan.body.items : [];
  const pace = paceOf(plan.body?.pace);
  const months = [-1, 0, 1, 2].map((n) => vnMonth(new Date(), n));
  const view = pickView(items, { xem, kenh, kieu }, today);
  const days = view.grid ? [] : byDay(view.shown, view.tab);
  const orders = items.reduce((sum, i) => sum + (Number(i.orders_with_code) || 0), 0);
  const focusOf = (i) => {
    const mine = isUuid(muc) && i.id === muc;
    const saved = mine && typeof ok === "string";
    const failed = mine && typeof error === "string";
    return { saved, failed, open: mine && !saved };
  };
  return (
    <main>
      <Nav role={role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <PageHead title={`Lịch nội dung tháng ${monthTitle(month)}`} intro="Bài web, mạng xã hội, video và bài Google của cả tháng. Trang này không tự đăng gì." />
      <Notice ok={ok} error={error} />
      <div className="plan-bar">
        <nav className="chips" aria-label="Tháng">
          {months.map((m) => <a key={m} className="chip" href={planHref({ month: m, kenh: view.channel, kieu })} aria-current={m === month ? "true" : undefined}>{monthTitle(m)}</a>)}
        </nav>
        {items.length ? (
          <nav className="chips" aria-label="Kiểu xem">
            <a className="chip" href={planHref({ month, kenh: view.channel })} aria-current={view.grid ? undefined : "true"}>Danh sách</a>
            <a className="chip" href={planHref({ month, kenh: view.channel, kieu: "lich" })} aria-current={view.grid ? "true" : undefined}>Lịch tháng</a>
          </nav>
        ) : null}
      </div>
      {plan.status === 403 ? <p role="alert">Chỉ admin và chủ xem được lịch nội dung (có doanh thu theo chiến dịch).</p> : null}
      {plan.status !== 200 && plan.status !== 403 ? <p role="alert">Không tải được lịch (mã {plan.status}).</p> : null}

      {items.length ? (
        <>
          <nav className="my-tabs" aria-label="Tình trạng">
            {TABS.map((t) => (
              <a key={t.key} href={planHref({ month, xem: t.key, kenh: view.channel })} aria-current={!view.grid && view.tab === t.key ? "page" : undefined}
                className={t.key === "can-xu-ly" && view.counts[t.key] ? "my-tab warn" : "my-tab"}>
                <strong>{view.counts[t.key]}</strong><span>{t.label}</span><small>{t.key === "da-dang" ? `${number(orders)} đơn có mã cả tháng` : t.hint}</small>
              </a>
            ))}
          </nav>
          <nav className="chips filter" aria-label="Kênh">
            <a className="chip" href={planHref({ month, xem: view.tab, kieu })} aria-current={view.channel ? undefined : "true"}>Mọi kênh {view.channelTotal}</a>
            {view.channels.map((c) => (
              <a key={c.key} className="chip" href={planHref({ month, xem: view.tab, kenh: c.key, kieu })} aria-current={view.channel === c.key ? "true" : undefined}>{c.label} {c.count}</a>
            ))}
          </nav>
          {view.grid ? <MonthGrid month={month} view={view} today={today} /> : null}
          {!view.grid && !days.length ? <p className="empty-box">{EMPTY[view.tab]}</p> : null}
          {days.map((d) => (
            <section key={d.day} className="panel plan-day" aria-label={dayTitle(d.day)}>
              <h2>{dayTitle(d.day)}{d.day === today ? <span className="badge state-ok">Hôm nay</span> : null}</h2>
              <ul className="plan-rows">
                {d.items.map((i) => <PlanRow key={text(i.id)} i={i} month={month} view={view} today={today} focus={focusOf(i)} />)}
              </ul>
            </section>
          ))}
        </>
      ) : null}

      {admin && items.length && pace && month >= vnMonth() ? (
        <details className="panel">
          <summary>Số bài mỗi tuần và video trùng</summary>
          <form method="post" action="/actions/content-plan-pace">
            <input type="hidden" name="month" value={text(month)} />
            <div className="field-grid">
              {PACE.map(({ key, channel, max }) => (
                <div key={key}>
                  <input type="hidden" name={`was_${key}`} value={pace[key]} />
                  <label className="field">{CHANNEL_LABELS[channel]}
                    <select name={key} defaultValue={pace[key]}>
                      {Array.from({ length: max + 1 }, (_, n) => <option key={n} value={n}>{n === 7 ? "7 (mỗi ngày)" : n}</option>)}
                    </select>
                  </label>
                </div>
              ))}
            </div>
            <p className="plan-save"><button type="submit">Lưu số bài</button></p>
            <p className="muted">
              Áp dụng từ ngày mai tới hết tháng {monthTitle(month)}, các tháng sau ONE lập lịch theo số này. Tăng thì ONE thêm bài vào ngày
              trống; giảm thì ONE bỏ qua bớt bài chưa đăng, app Marketing tự gỡ các bài đó ở lượt đồng bộ sau.
            </p>
          </form>
          {items.some((i) => i.channel === "video" && i.state !== "skipped") ? (
            <form method="post" action="/actions/content-plan-videos">
              <input type="hidden" name="month" value={text(month)} />
              <button type="submit" className="btn btn-quiet">Thay video trùng sản phẩm</button>
              <p className="muted">
                Từ ngày mai tới hết tháng {monthTitle(month)}, video nào cùng sản phẩm với video khác trong vòng 14 ngày, hoặc trùng cả góc nội
                dung, được thay bằng sản phẩm hoặc góc khác vào đúng ngày đó. App Marketing bỏ mục cũ, kể cả mục đã viết kịch bản nhưng
                chưa tải video lên. Video đã đăng và video anh đã sửa ở đây thì giữ nguyên.
              </p>
            </form>
          ) : null}
        </details>
      ) : null}

      {admin && plan.status === 200 && !items.length ? (
        <section>
          <h2>Lập lịch tháng {monthTitle(month)}</h2>
          <p>Tháng này chưa có lịch. Chọn số bài, ONE chia đều vào các ngày còn lại; chỉ lưu nội bộ, không đăng gì.</p>
          <form method="post" action="/actions/content-plan-create">
            <input type="hidden" name="month" value={text(month)} />
            <div className="field-grid">
              <label className="field">Bài website mỗi tuần<input name="web_per_week" type="number" min={0} max={7} defaultValue={2} /></label>
              <label className="field">Bài Facebook mỗi tuần<input name="facebook_per_week" type="number" min={0} max={14} defaultValue={3} /></label>
              <label className="field">Video ngắn mỗi tuần<input name="video_per_week" type="number" min={0} max={7} defaultValue={2} /></label>
              <label className="field">Bài Zalo OA mỗi tuần<input name="oa_per_week" type="number" min={0} max={7} defaultValue={7} /></label>
              <label className="field">Bài Google mỗi tuần<input name="google_per_week" type="number" min={0} max={7} defaultValue={7} /></label>
              <label className="field">Broadcast Zalo OA trong tháng<input name="oa_broadcasts" type="number" min={0} max={MAX_BROADCASTS} defaultValue={2} /></label>
            </div>
            <p className="plan-save"><button type="submit">Lập lịch</button></p>
          </form>
        </section>
      ) : null}

      {admin && plan.status === 200 ? (
        <details className="help">
          <summary>Lịch này chạy thế nào?</summary>
          <p>Chủ đề lấy từ từ khóa Google có cơ hội (website trước) và sản phẩm bán chạy 90 ngày (Facebook và video trước).</p>
          <p>
            Bài web và Facebook do agent Marketing soạn, chủ duyệt rồi mới đăng; bài nào app Marketing đã nhận thì app làm. Video, bài
            Zalo OA và bài Google do app Marketing nhận làm rồi đăng đúng ngày: anh duyệt trong app, hoặc bật tự đăng từng kênh ở trang
            Tự động của app. App cần quyền &quot;Đọc kế hoạch video&quot;. Bài broadcast gửi tới người quan tâm OA sau khi anh duyệt đợt.
          </p>
          <p>
            Mỗi mục có một mã chiến dịch (ONE-…). Khi soạn bài từ báo cáo Marketing, chọn mục lịch để bài mang mã đó. &quot;Đơn có mã&quot; là
            đơn có ghi mã trong ghi chú: chắc chắn khách dùng mã, không có nghĩa mọi đơn khác không liên quan, và cũng không chứng minh
            bài làm ra đơn.
          </p>
        </details>
      ) : null}
    </main>
  );
}

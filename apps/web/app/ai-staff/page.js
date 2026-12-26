import Link from "next/link";
import { isUuid } from "../lib/api.mjs";
import { AUTO, CHANNEL, DEPARTMENTS, MAX_BODY, MAX_DECIDE, ZALO_PROBLEM, ZALO_STATE, autoSent, prechecked, zaloManyLabel } from "../lib/aistaff.mjs";
import { CopyButton } from "../lib/CopyButton.js";
import { Nav, Notice } from "../lib/messages.js";
import { LoadError, PageHead } from "../lib/PageParts.js";
import { text } from "../lib/report.mjs";
import { load } from "../lib/session.js";
import { vnDateTime } from "../lib/datetime.mjs";
import { PARTS, draftKind, draftKindLabel, partHref, pickKind, pickPart } from "../lib/aistaffview.mjs";
import { dueText, groupOf, pageTime } from "../lib/mycases.mjs";
import { wordingView } from "../lib/wordings.mjs";
import { Wordings } from "./Wordings.js";

export const dynamic = "force-dynamic";

function n(value) {
  return Number(value) || 0;
}

// ONE-149: A+ rules (GOVERNANCE v0.5): status and why a rule stopped.
const RULE_STATUS = { pending: "Chờ anh/chị duyệt", active: "Đang chạy", rejected: "Đã từ chối", paused: "Đã dừng", expired: "Hết hạn" };
const STOP_REASON = { owner: "anh/chị bấm dừng", stop_all: "Dừng tất cả tự quyền", limit: "chạm hạn mức tin/ngày",
  template_changed: "mẫu tin đã đổi", expired: "hết hạn", rejected: "bị từ chối",
  complaint: "có khách phàn nàn", opt_out: "có khách xin ngừng nhận tin", failed: "nhiều tin gửi lỗi", auditor: "Kiểm soát nêu cảnh báo" };
const money = (v) => `${n(v).toLocaleString("vi-VN")} đ`;

// ONE-139: departments the owner hands to AI, and the messages AI prepared for him to send (phone/Zalo).
// "Đã gửi" records that the owner sent it, and the case moves to its next step.
// ONE-151: four parts behind tabs (?xem=), messages filtered by kind (?loai=), each message short until opened.
const one = (v) => (typeof v === "string" ? v : "");
const TONE = { over: "due due-over", today: "due due-today" };

const zstate = (d) => (Object.hasOwn(ZALO_STATE, d?.zalo ?? "") ? d.zalo : null);
const inApp = (d) => zstate(d) === "queued" || zstate(d) === "claimed";

function Hidden({ id, op, children }) {
  return (
    <form id={id} method="post" action="/actions/ai-staff">
      <input type="hidden" name="op" value={op} />
      {children}
    </form>
  );
}

export default async function AiStaff({ searchParams }) {
  const params = await searchParams;
  const { ok, error } = params;
  const now = pageTime();
  const me = await load("/me");
  const data = await load("/org/agent-staff");
  const body = data.status === 200 && data.body && typeof data.body === "object" ? data.body : null;
  const departments = Array.isArray(body?.departments) ? body.departments.filter((d) => DEPARTMENTS.includes(d?.department)) : [];
  const calls = Array.isArray(body?.calls) ? body.calls.filter((c) => isUuid(c?.case_id)) : [];
  const drafts = Array.isArray(body?.drafts) ? body.drafts.filter((d) => isUuid(d?.id) && isUuid(d?.case_id)) : [];
  const [auto, wordsRes] = body ? await Promise.all([load("/org/autonomy"), load("/org/agent-staff/wordings")]) : [null, null];
  const words = wordingView(wordsRes?.status === 200 ? wordsRes.body : null); // ONE-229
  const ab = auto?.status === 200 && auto.body && typeof auto.body === "object" ? auto.body : null;
  const rules = Array.isArray(ab?.rules) ? ab.rules.filter((r) => isUuid(r?.id)) : [];
  const done = Array.isArray(ab?.today) ? ab.today.filter((t) => isUuid(t?.id) && isUuid(t?.case_id)) : [];
  const running = rules.filter((r) => r.status === "active");
  // ONE-225: why no rule can really send now (from the API); null when it can.
  const zaloProblem = typeof ab?.zalo_problem === "string" ? ZALO_PROBLEM[ab.zalo_problem] || ZALO_PROBLEM.no_app : null;
  const enabled = departments.filter((d) => d.enabled).length;
  const counts = { drafts: drafts.length, calls: calls.length, words: words.proposed.length, auto: rules.filter((r) => r.status === "active").length, depts: enabled };
  const part = pickPart(one(params?.xem), counts);
  const { kinds, kind, shown } = pickKind(drafts, one(params?.loai));
  // ONE-195 (A1): "Chọn tất cả" ticks every message shown (at most MAX_DECIDE); the owner still reads and unticks.
  const all = one(params?.chon) === "tat-ca";
  // ONE-153: one app holds "Gửi Zalo"; a message it holds (queued/claimed) is not marked sent by hand meanwhile.
  const zaloApp = typeof body?.zalo_app === "string" && body.zalo_app ? body.zalo_app : null;
  const hints = {
    drafts: drafts.length ? "AI soạn sẵn, anh gửi" : "Chưa có tin",
    calls: `Đã giao hôm nay ${n(body?.calls_today)} / ${n(body?.calls_per_day) || 5}`,
    words: words.proposed.length ? "đề xuất chờ anh/chị" : "Chưa có đề xuất mới",
    auto: `${rules.length} quy tắc · làm hôm nay ${done.length}`,
    depts: `${enabled} / ${departments.length} phòng đang bật`,
  };
  return (
    <main>
      <Nav role={me.body?.role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <PageHead title="AI làm thay (việc với khách)" intro="AI soạn sẵn tin gửi khách cho phòng chưa có người, theo từng Việc. Anh/chị sao chép, gửi qua Zalo hoặc điện thoại, rồi bấm Đã gửi. ONE chỉ tự gửi tin nhắc nợ khi anh/chị đã duyệt một quy tắc gửi thật ở phần Tự quyền. Việc nội bộ trong app quản lý (điều phối thợ, nhắc hẹn, nhắc chấm công) do Nhân viên AI của app đó làm, không đặt ở đây." />
      <Notice ok={ok} error={error} />
      <LoadError status={data.status} forbidden="Chỉ chủ doanh nghiệp xem được trang này." />
      {body ? (
        <>
          <nav className="my-tabs" aria-label="Phần của trang">
            {PARTS.map((p) => (
              <a key={p.key} href={partHref(p.key, "")} className="my-tab" aria-current={part === p.key ? "page" : undefined}>
                <strong>{counts[p.key]}</strong><span>{p.label}</span><small>{hints[p.key]}</small>
              </a>
            ))}
          </nav>

          {part === "drafts" ? (
            <section aria-label="Tin AI soạn chờ gửi">
              {words.proposed.length ? (
                <p className="note-warn">Anh/chị hay sửa cùng một câu. ONE có {words.proposed.length} đề xuất sửa mẫu: <a href={partHref("words", "")}>Xem Mẫu tin</a></p>
              ) : null}
              {kinds.length > 1 ? (
                <nav className="chips filter" aria-label="Loại tin">
                  <a className="chip" href={partHref("drafts", "")} aria-current={kind === "" ? "true" : undefined}>Tất cả {drafts.length}</a>
                  {kinds.map((k) => (
                    <a key={k.key} className="chip" href={partHref("drafts", k.key)} aria-current={kind === k.key ? "true" : undefined}>{k.label} {k.count}</a>
                  ))}
                </nav>
              ) : null}
              {shown.length === 0 ? <p className="empty">Chưa có tin nào chờ gửi. Bật AI làm thay cho một phòng ở ô Phòng giao AI; tin mới xuất hiện ở đây sau vài phút.</p> : (
                <form method="post" action="/actions/ai-staff" className="ai-drafts">
                  <input type="hidden" name="op" value="decide" />
                  <div className="bulk-bar">
                    <span>Đánh dấu nhiều tin cùng lúc (tối đa {MAX_DECIDE}), rồi bấm: {all
                      ? <a href={partHref("drafts", kind)}>Bỏ chọn tất cả</a>
                      : <a href={`${partHref("drafts", kind)}&chon=tat-ca`}>Chọn tất cả</a>}</span>
                    <div className="bulk-actions">
                      {zaloApp ? <button type="submit" name="decision" value="zalo" className="btn" title={`App ${zaloApp} gửi qua Zalo Bot đúng tin đã lưu`}>{zaloManyLabel(prechecked(shown, all, inApp))}</button> : null}
                      <button type="submit" name="decision" value="sent" className={zaloApp ? "btn btn-quiet" : "btn"}>Đã gửi các tin đã chọn</button>
                      <button type="submit" name="decision" value="skip" className="btn btn-quiet">Tôi tự làm các Việc đã chọn</button>
                    </div>
                    {zaloApp ? <small className="bulk-note">Gửi qua Zalo nhiều tin gửi đúng chữ <strong>đã lưu</strong>. Chữ sửa trong ô mà chưa bấm Lưu bản sửa sẽ không được gửi.</small> : null}
                  </div>
                  <ul className="my-cards">
                    {shown.map((d, i) => {
                      const g = groupOf(d, now);
                      const text0 = typeof d.body === "string" ? d.body : "";
                      return (
                        <li key={d.id} className="my-card draft-card">
                          <input type="checkbox" name="id" value={d.id} className="draft-check" defaultChecked={all && i < MAX_DECIDE && !inApp(d)} aria-label={`Chọn tin: ${text(d.case_title)}`} />
                          <div className="draft-main">
                            <div className="my-card-top">
                              <span className="row-meta"><span className="kind-pill">{draftKindLabel(draftKind(d))}</span> {text(d.department_name)} · {text(d.step_title)}{d.edited ? " · anh/chị đã sửa" : ""}</span>
                              <span className={TONE[g] || "due"}>{dueText(d, now)}</span>
                            </div>
                            <h3 className="my-card-title">{text(d.case_title)}</h3>
                            <p className="draft-preview">{text0}</p>
                            {zstate(d) ? <p className="row-meta" role="status">{ZALO_STATE[zstate(d)]}</p> : null}
                            <div className="my-actions">
                              {zaloApp && !inApp(d) ? <button type="submit" form={`edit-${d.id}`} name="op" value="zalo" className="btn" title={`App ${zaloApp} gửi qua Zalo Bot cho khách đã gắn Zalo`}>Gửi qua Zalo</button> : null}
                              {zstate(d) === "queued" ? <button type="submit" form={`zalo-cancel-${d.id}`} className="btn btn-quiet">Lấy lại</button> : null}
                              <CopyButton value={text0} sourceId={`body-${d.id}`} className="btn" />
                              {inApp(d) ? null : <button type="submit" form={`sent-${d.id}`} className="btn btn-quiet">Đã gửi</button>}
                              <details>
                                <summary className="btn btn-quiet">Xem, sửa tin</summary>
                                <textarea id={`body-${d.id}`} form={`edit-${d.id}`} name="body" className="draft-body" rows={5} maxLength={MAX_BODY} defaultValue={text0} aria-label="Nội dung tin" />
                                <div className="draft-edit-actions">
                                  <button type="submit" form={`edit-${d.id}`} name="op" value="edit" className="btn">Lưu bản sửa</button>
                                  <small>Sao chép lấy đúng chữ đang có trong ô. Sửa chữ thì bấm Lưu bản sửa để ONE ghi đúng tin đã gửi.{zaloApp ? " Gửi qua Zalo gửi đúng chữ trong ô (tự lưu bản sửa)." : ""}</small>
                                </div>
                              </details>
                              <details className="more">
                                <summary className="btn btn-quiet">Khác</summary>
                                <div className="more-list">
                                  <button type="submit" form={`redraft-${d.id}`} className="btn btn-quiet">Soạn lại theo số mới nhất</button>
                                  <button type="submit" form={`skip-${d.id}`} className="btn btn-quiet">Tôi tự làm Việc này</button>
                                  <Link href={`/cases/${d.case_id}`}>Xem Việc</Link>
                                </div>
                              </details>
                            </div>
                          </div>
                        </li>
                      );
                    })}
                  </ul>
                </form>
              )}
              {shown.map((d) => (
                <span key={d.id} hidden>
                  {/* No hidden op: "Lưu bản sửa" and "Gửi qua Zalo" both send the text in the box, each with its own op. */}
                  <form id={`edit-${d.id}`} method="post" action="/actions/ai-staff"><input type="hidden" name="draft" value={d.id} /></form>
                  <Hidden id={`redraft-${d.id}`} op="redraft"><input type="hidden" name="draft" value={d.id} /></Hidden>
                  <Hidden id={`zalo-cancel-${d.id}`} op="zalo-cancel"><input type="hidden" name="draft" value={d.id} /></Hidden>
                  <Hidden id={`sent-${d.id}`} op="decide"><input type="hidden" name="decision" value="sent" /><input type="hidden" name="id" value={d.id} /></Hidden>
                  <Hidden id={`skip-${d.id}`} op="decide"><input type="hidden" name="decision" value="skip" /><input type="hidden" name="id" value={d.id} /></Hidden>
                </span>
              ))}
              {shown.length ? <p><small>{zaloApp ? "Gửi qua Zalo các tin đã chọn: gửi đúng tin đã lưu (sửa trong ô thì bấm Lưu bản sửa trước); tin không gửi được vẫn ở lại đây. " : ""}Soạn lại: AI viết lại theo số nợ, ngày mới nhất (ví dụ khách vừa trả một phần); bản anh/chị sửa sẽ bị thay. Tôi tự làm: Việc về Việc của tôi, tin này bỏ.{zaloApp ? ` Gửi qua Zalo: app ${zaloApp} gửi đúng tin này qua Zalo Bot cho khách đã gắn Zalo; gửi xong Việc tự sang bước kế, khách chưa gắn Zalo thì tin quay lại anh/chị.` : ""}</small></p> : null}
            </section>
          ) : null}

          {part === "calls" ? (
            <section aria-label="Anh gọi hôm nay">
              <p><small>Mỗi ngày tối đa {n(body.calls_per_day) || 5} cuộc gọi mới được giao cho anh/chị, khoản tiền lớn nhất trước. Cuộc gọi còn lại chờ ngày sau; riêng nhắc nợ thì AI soạn thêm một tin thay cuộc gọi. Gọi xong, ghi kết quả ở Việc.</small></p>
              {calls.length === 0 ? <p className="empty">Hôm nay chưa có cuộc gọi nào.</p> : (
                <ul className="my-cards">
                  {calls.map((c) => {
                    const g = groupOf(c, now);
                    return (
                      <li key={c.case_id} className="my-card call-card">
                        <div className="call-text">
                          <span className="row-meta">{text(c.step_title)}</span>
                          <h3 className="my-card-title">{text(c.case_title)}</h3>
                        </div>
                        <div className="call-side">
                          <span className={TONE[g] || "due"}>{dueText(c, now)}</span>
                          <Link className="btn" href={`/cases/${c.case_id}`}>Ghi kết quả</Link>
                        </div>
                      </li>
                    );
                  })}
                </ul>
              )}
            </section>
          ) : null}

          {part === "words" ? <Wordings view={words} ruleRunning={running.length > 0} /> : null}

          {part === "auto" && ab ? (
            <div className="my-layout">
              <section className="my-main" aria-label="Tự quyền (A+): AI tự làm theo quy tắc anh/chị duyệt">
                {running.some((r) => r.channel === "app_zalo") ? (
                  <p className="note-warn"><strong>Đang gửi thật:</strong> ONE tự gửi tin nhắc nợ qua Zalo theo quy tắc anh/chị đã duyệt, không hỏi từng tin. Bấm Dừng tất cả tự quyền để ngừng ngay.</p>
                ) : null}
                {zaloProblem ? <p className="note-warn"><strong>Chưa gửi thật qua Zalo được.</strong> {zaloProblem}</p> : null}
                <p><strong>Chạy thử</strong>: ONE chỉ ghi lại tin nào sẽ tự gửi, anh/chị vẫn tự gửi. <strong>Gửi thật qua Zalo</strong>: app bán hàng gửi đúng tin mẫu cho khách đã gắn Zalo. Chỉ nhắc nợ khách đã mua hàng, khoản đến {money(AUTO.maxAmount)}, {AUTO.firstHour}h–{AUTO.lastHour}h, tối đa {AUTO.maxDays} ngày mỗi lần duyệt.</p>
                {rules.length === 0 ? <p className="empty">Chưa có quy tắc nào.</p> : (
                  <ul className="my-cards">
                    {rules.map((r) => (
                      <li key={r.id} className="my-card">
                        <div className="my-card-top">
                          <h3 className="my-card-title">{text(r.title)}</h3>
                          <span className={r.status === "active" ? "due due-new" : r.status === "pending" ? "due due-today" : "due"}>{RULE_STATUS[r.status] || text(r.status)}</span>
                        </div>
                        <span className="row-meta">{CHANNEL[r.channel] || text(r.channel)} · {n(r.daily_limit)} tin/ngày · nợ đến {money(r.max_amount_minor)} · {n(r.send_from_hour)}h–{n(r.send_to_hour)}h{r.status === "active" && vnDateTime(r.valid_until) ? ` · đến ${vnDateTime(r.valid_until)}` : ""}{r.stopped_reason && r.status !== "active" ? ` · ${STOP_REASON[r.stopped_reason] || text(r.stopped_reason)}` : ""}</span>
                        <div className="rule-foot">
                          <span>Hôm nay: <strong>{n(r.today)}</strong></span>
                          {r.status === "active" ? (
                            <form method="post" action="/actions/ai-staff">
                              <input type="hidden" name="op" value="pause" />
                              <input type="hidden" name="rule" value={r.id} />
                              <button type="submit" className="btn btn-quiet">Dừng</button>
                            </form>
                          ) : null}
                          {r.status === "pending" ? <Link className="btn" href="/approvals">Mở Chờ duyệt</Link> : null}
                        </div>
                      </li>
                    ))}
                  </ul>
                )}
                <div className="quick-actions">
                  <details className="quick">
                    <summary className="btn btn-quiet">Tạo quy tắc nhắc nợ</summary>
                    <form method="post" action="/actions/ai-staff" className="auto-rule">
                      <input type="hidden" name="op" value="rule" />
                      <input type="hidden" name="kind" value="collect_remind" />
                      <label>Cách chạy <select name="channel" defaultValue="dry_run">
                        <option value="dry_run">{CHANNEL.dry_run}</option>
                        <option value="app_zalo" disabled={zaloProblem !== null}>{CHANNEL.app_zalo}</option>
                      </select></label>
                      <label>Tối đa tin/ngày <input type="number" name="daily_limit" min={1} max={AUTO.maxDaily} defaultValue={10} required /></label>
                      <label>Khoản nợ tối đa (đ) <input type="number" name="max_amount_minor" min={1000} max={AUTO.maxAmount} step={1000} defaultValue={AUTO.maxAmount} required /></label>
                      <label>Từ giờ <input type="number" name="send_from_hour" min={AUTO.firstHour} max={AUTO.lastHour - 1} defaultValue={AUTO.firstHour} required /></label>
                      <label>Đến giờ <input type="number" name="send_to_hour" min={AUTO.firstHour + 1} max={AUTO.lastHour} defaultValue={AUTO.lastHour} required /></label>
                      <label>Hiệu lực (ngày) <input type="number" name="valid_days" min={1} max={AUTO.maxDays} defaultValue={AUTO.maxDays} required /></label>
                      <button type="submit" className="btn">Gửi quy tắc sang Chờ duyệt</button>
                      <p><small>Agent phòng Tài chính đề xuất quy tắc; anh/chị duyệt ở Chờ duyệt thì mới chạy. Chạm hạn mức ngày, đổi mẫu tin hoặc hết hạn thì quy tắc tự dừng. Quy tắc gửi thật còn tự dừng khi có khách phàn nàn, xin ngừng nhận tin, 3 tin lỗi trong 24 giờ, hoặc Kiểm soát nêu cảnh báo; tin chưa gửi quay về anh/chị.</small></p>
                    </form>
                  </details>
                  {running.length ? (
                    <form method="post" action="/actions/ai-staff">
                      <input type="hidden" name="op" value="stop_all" />
                      <button type="submit" className="btn-danger">Dừng tất cả tự quyền</button>
                    </form>
                  ) : null}
                </div>
              </section>
              <aside className="my-side">
                <section className="panel my-side-panel" aria-labelledby="auto-today">
                  <h2 id="auto-today">Đã tự làm hôm nay <span className="muted">{done.length}</span></h2>
                  {done.length === 0 ? <p className="empty">Hôm nay chưa có tin nào thuộc quy tắc.</p> : (
                    <ul className="done-list">
                      {done.map((t) => (
                        <li key={t.id}>
                          <details>
                            <summary><Link href={`/cases/${t.case_id}`}>{text(t.case_title)}</Link></summary>
                            <small>{autoSent(t)} · {money(t.amount_minor)}{vnDateTime(t.created_at) ? ` · ${vnDateTime(t.created_at)}` : ""}{t.draft_status === "pending" && t.zalo !== "queued" && t.zalo !== "claimed" ? " · tin vẫn chờ anh/chị gửi" : ""}</small>
                            {typeof t.body === "string" ? <pre className="content-box">{text(t.body)}</pre> : null}
                          </details>
                        </li>
                      ))}
                    </ul>
                  )}
                </section>
              </aside>
            </div>
          ) : null}

          {part === "depts" ? (
            <section aria-label="Phòng giao cho AI">
              <ul className="my-cards">
                {departments.map((d) => (
                  <li key={d.department} className="my-card call-card">
                    <div className="call-text">
                      <h3 className="my-card-title">{text(d.name)}</h3>
                      <span className="row-meta">{d.work_only ? `${d.has_agent ? "" : "Chưa có agent phòng này. "}Chỉ làm Việc nội bộ anh/chị hoặc CEO giao cho AI, agent khác kiểm lại · ${n(d.agent_cases)} Việc AI đang giữ` : d.has_agent ? `${n(d.agent_cases)} Việc AI đang giữ · ${n(d.unassigned)} Việc chưa ai nhận` : "Chưa có agent phòng này: chỉ giao việc cần người cho anh/chị."}</span>
                    </div>
                    <form method="post" action="/actions/ai-staff" className="call-side">
                      <input type="hidden" name="op" value="department" />
                      <input type="hidden" name="department" value={d.department} />
                      <input type="hidden" name="enabled" value={d.enabled ? "0" : "1"} />
                      {d.enabled ? <span className="due due-new">Đang bật</span> : null}
                      <button type="submit" className={d.enabled ? "btn btn-quiet" : "btn"}>{d.enabled ? "Tắt AI làm thay" : "Bật AI làm thay"}</button>
                    </form>
                  </li>
                ))}
              </ul>
              <p><small>Bật: Việc chưa ai nhận của phòng sẽ được giao ngay. Bước nhắn tin có mẫu thì AI soạn tin; bước gọi điện, giao hàng hay quyết định thì giao anh/chị. Tắt: Việc đã giao giữ nguyên, có thể giao lại ở trang Việc. Phòng Chiến lược, Sản phẩm, Kỹ thuật hệ thống, Kiểm soát chỉ làm Việc nội bộ được giao cho AI, mỗi lượt có tốn tiền AI.</small></p>
            </section>
          ) : null}
        </>
      ) : null}
    </main>
  );
}

import { Nav, Notice } from "../lib/messages.js";
import { PageHead } from "../lib/PageParts.js";
import { CHANNEL_LABELS, DAILY_CHANNELS, MAX_BROADCASTS, MAX_CTA, MAX_KEYWORD, MAX_MESSAGE, MAX_PRODUCT, MAX_TOPIC, PACE, paceOf, PLATFORMS, STATE_LABELS, postLink, statsText, validMonth, vnMonth } from "../lib/contentplan.mjs";
import { formatVnd, number, text } from "../lib/report.mjs";
import { load } from "../lib/session.js";

export const dynamic = "force-dynamic";

// ONE-050 (ADR-0006 D5): monthly content calendar. The API builds the plan and computes every
// result; nothing on this page posts anything. Posts are prepared from Marketing reports.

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

function videoTopic(i) {
  return (
    <>
      {i.product ? <div>sản phẩm: {text(i.product)}</div> : null}
      {i.key_message ? <div>ý chính: {text(i.key_message)}</div> : null}
      {Array.isArray(i.platforms) ? <div>kênh: {i.platforms.map((p) => PLATFORMS[p] || text(p)).join(", ")}</div> : null}
      {i.script_brief ? (
        <details>
          <summary>Bản giao kịch bản (chép dán vào skill video)</summary>
          <textarea readOnly rows={12} cols={60} defaultValue={text(i.script_brief)} />
        </details>
      ) : null}
    </>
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

function oaTopic(i) {
  return (
    <>
      {i.broadcast ? <div><strong>gửi broadcast</strong></div> : null}
      {i.product ? <div>sản phẩm: {text(i.product)}</div> : null}
      {i.key_message ? <div>ý chính: {text(i.key_message)}</div> : null}
    </>
  );
}

// ONE-214: a Google Business post is written and posted by the marketing app after the owner approves it there.
function googleCell(i) {
  if (i.state === "skipped") return "—";
  return i.app_id ? "xem ở Số liệu theo kênh" : "chưa có app nhận (app Marketing đọc kế hoạch khi đồng bộ)";
}

function oaFields(i) {
  const google = i.channel === "google_business";
  return (
    <>
      <input type="hidden" name={google ? "google" : "oa"} value="1" />
      <div>
        <input name="product" maxLength={MAX_PRODUCT} size={20} defaultValue={text(i.product)} placeholder="sản phẩm" />{" "}
        <input name="key_message" maxLength={MAX_MESSAGE} size={30} defaultValue={text(i.key_message)} placeholder="ý chính" required />{" "}
        <input name="cta" maxLength={MAX_CTA} size={20} defaultValue={text(i.cta)} placeholder="câu kêu gọi" />
      </div>
      {google ? null : <label><input type="checkbox" name="broadcast" value="1" defaultChecked={i.broadcast === true} /> Gửi broadcast (tối đa {MAX_BROADCASTS} bài/tháng)</label>}{" "}
    </>
  );
}

function videoFields(i) {
  const chosen = new Set(Array.isArray(i.platforms) ? i.platforms : []);
  return (
    <>
      <input type="hidden" name="video" value="1" />
      <div>
        <input name="product" maxLength={MAX_PRODUCT} size={20} defaultValue={text(i.product)} placeholder="sản phẩm" />{" "}
        <input name="key_message" maxLength={MAX_MESSAGE} size={30} defaultValue={text(i.key_message)} placeholder="ý chính" required />{" "}
        <input name="cta" maxLength={MAX_CTA} size={20} defaultValue={text(i.cta)} placeholder="câu kêu gọi" />
      </div>
      <div>
        {Object.entries(PLATFORMS).map(([key, label]) => (
          <label key={key}><input type="checkbox" name="platforms" value={key} defaultChecked={chosen.has(key)} /> {label} </label>
        ))}
      </div>
    </>
  );
}

export default async function ContentPlan({ searchParams }) {
  const { ok, error, month: asked } = await searchParams;
  const month = validMonth(asked) ? asked : vnMonth();
  const me = await load("/me");
  const role = me.body?.role;
  const admin = role === "admin" || role === "owner";
  const plan = admin ? await load(`/org/content-plan?month=${month}`) : { status: 403, body: null };
  const items = plan.status === 200 && Array.isArray(plan.body?.items) ? plan.body.items : [];
  const pace = paceOf(plan.body?.pace);
  const months = [-1, 0, 1, 2].map((n) => vnMonth(new Date(), n));
  return (
    <main>
      <Nav role={role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />
      <PageHead title={`Lịch nội dung tháng ${text(month)}`} intro="Bài đăng web, mạng xã hội, video ngắn, bài Zalo OA và bài Google theo tháng; bài web/Facebook do agent Marketing soạn, chủ duyệt rồi mới đăng; video, bài Zalo OA và bài Google do app Marketing nhận làm rồi đăng đúng ngày; anh duyệt trong app, hoặc bật tự đăng từng kênh ở trang Tự động của app." />
      <Notice ok={ok} error={error} />
      <p>
        {months.map((m) => <span key={m}>{m === month ? <strong>{m}</strong> : <a href={`/content-plan?month=${m}`}>{m}</a>} </span>)}
      </p>
      {plan.status === 403 ? <p role="alert">Chỉ admin và chủ xem được lịch nội dung (có doanh thu theo chiến dịch).</p> : null}
      {plan.status !== 200 && plan.status !== 403 ? <p role="alert">Không tải được lịch (mã {plan.status}).</p> : null}
      <p>
        Mỗi mục có một mã chiến dịch (ONE-…). Khi soạn bài từ báo cáo Marketing, chọn mục lịch để bài mang mã đó. Kết quả do hệ
        thống tính: nhấp/hiển thị Google của chính trang bài (website), và đơn hàng có ghi mã trong ghi chú. &quot;Đơn có mã&quot; là
        chắc chắn khách dùng mã; không có nghĩa mọi đơn khác không liên quan, và cũng không chứng minh bài làm ra đơn.
      </p>
      {admin && items.length && pace && month >= vnMonth() ? (
        <section>
          <h2>Số bài mỗi tuần</h2>
          <form method="post" action="/actions/content-plan-pace">
            <input type="hidden" name="month" value={text(month)} />
            <p>
              {PACE.map(({ key, channel, max }) => (
                <span key={key}>
                  <input type="hidden" name={`was_${key}`} value={pace[key]} />
                  <label>{CHANNEL_LABELS[channel]}{" "}
                    <select name={key} defaultValue={pace[key]}>
                      {Array.from({ length: max + 1 }, (_, n) => <option key={n} value={n}>{n === 7 ? "7 (mỗi ngày)" : n}</option>)}
                    </select>
                  </label>{" "}
                </span>
              ))}
              <button type="submit">Lưu số bài</button>
            </p>
            <p>
              Áp dụng từ ngày mai tới hết tháng {text(month)}, các tháng sau ONE lập lịch theo số này. Tăng thì ONE thêm bài vào ngày
              trống; giảm thì ONE bỏ qua bớt bài chưa đăng, app Marketing tự gỡ các bài đó ở lượt đồng bộ sau.
            </p>
          </form>
          {items.some((i) => i.channel === "video" && i.state !== "skipped") ? (
            <form method="post" action="/actions/content-plan-videos">
              <input type="hidden" name="month" value={text(month)} />
              <button type="submit">Thay video trùng sản phẩm</button>
              <p>
                Từ ngày mai tới hết tháng {text(month)}, video nào cùng sản phẩm với video khác trong vòng 14 ngày, hoặc trùng cả góc nội
                dung, được thay bằng sản phẩm hoặc góc khác vào đúng ngày đó. App Marketing bỏ mục cũ, kể cả mục đã viết kịch bản nhưng
                chưa tải video lên. Video đã đăng và video anh đã sửa ở đây thì giữ nguyên.
              </p>
            </form>
          ) : null}
        </section>
      ) : null}
      {items.length ? (
        <table>
          <thead><tr><th>Ngày</th><th>Kênh</th><th>Chủ đề</th><th>Mã</th><th>Trạng thái</th><th>Kết quả bài</th><th>Đơn có mã</th>{admin ? <th>Sửa</th> : null}</tr></thead>
          <tbody>
            {items.map((i) => (
              <tr key={text(i.id)}>
                <td>{text(i.planned_on)}{i.went_out_on ? <div>đăng {text(i.went_out_on)}</div> : null}</td>
                <td>{CHANNEL_LABELS[i.channel] || text(i.channel)}</td>
                <td>{text(i.topic)}{i.keyword ? <div>từ khóa: {text(i.keyword)}</div> : null}{i.channel === "video" ? videoTopic(i) : DAILY_CHANNELS.includes(i.channel) ? oaTopic(i) : null}</td>
                <td><code>{text(i.campaign)}</code></td>
                <td>{STATE_LABELS[i.state] || text(i.state)}{postLink(i.post_url) ? <div><a href={postLink(i.post_url)} target="_blank" rel="noopener noreferrer nofollow">xem bài</a></div> : null}{statsText(i.app_stats) ? <div>{statsText(i.app_stats)}</div> : null}</td>
                <td>{i.channel === "video" ? videoCell(i.video, i.state) : i.channel === "zalo_oa" ? oaCell(i.zalo_oa, i.state) : i.channel === "google_business" ? googleCell(i) : i.channel === "facebook_page" ? (facebookCell(i.facebook) || (i.went_out_on ? "chưa có số (cần nguồn Facebook Page)" : "—")) : searchCell(i.search)}</td>
                <td>{number(i.orders_with_code)} đơn · {formatVnd(i.revenue_with_code_minor)}</td>
                {admin ? (
                  <td>
                    <form method="post" action="/actions/content-plan-item">
                      <input type="hidden" name="item_id" value={text(i.id)} />
                      <input type="hidden" name="month" value={text(month)} />
                      <input name="planned_on" type="date" defaultValue={text(i.planned_on)} />{" "}
                      <input name="topic" maxLength={MAX_TOPIC} size={24} defaultValue={text(i.topic)} />{" "}
                      <input name="keyword" maxLength={MAX_KEYWORD} size={14} defaultValue={text(i.keyword)} placeholder="từ khóa" />{" "}
                      <select name="status" defaultValue={i.status === "skipped" ? "skipped" : "planned"}>
                        <option value="planned">giữ</option><option value="skipped">bỏ qua</option>
                      </select>{" "}
                      {i.channel === "video" ? videoFields(i) : DAILY_CHANNELS.includes(i.channel) ? oaFields(i) : null}
                      <button type="submit">Lưu</button>
                    </form>
                  </td>
                ) : null}
              </tr>
            ))}
          </tbody>
        </table>
      ) : plan.status === 200 ? <p>Chưa có lịch cho tháng này.</p> : null}

      {admin && plan.status === 200 && !items.length ? (
        <>
          <section>
            <h2>Lập lịch tháng {text(month)}</h2>
            <form method="post" action="/actions/content-plan-create">
              <input type="hidden" name="month" value={text(month)} />
              <p>
                <label>Bài website mỗi tuần <input name="web_per_week" type="number" min={0} max={7} defaultValue={2} /></label>{" "}
                <label>Bài Facebook mỗi tuần <input name="facebook_per_week" type="number" min={0} max={14} defaultValue={3} /></label>{" "}
                <label>Video ngắn mỗi tuần <input name="video_per_week" type="number" min={0} max={7} defaultValue={2} /></label>{" "}
                <label>Bài Zalo OA mỗi tuần <input name="oa_per_week" type="number" min={0} max={7} defaultValue={7} /></label>{" "}
                <label>Bài Google mỗi tuần <input name="google_per_week" type="number" min={0} max={7} defaultValue={7} /></label>{" "}
                <label>Broadcast trong tháng <input name="oa_broadcasts" type="number" min={0} max={MAX_BROADCASTS} defaultValue={2} /></label>{" "}
                <button type="submit">Lập lịch</button>
              </p>
              <p>
                Hệ thống chia đều các ngày còn lại trong tháng, lấy chủ đề từ từ khóa Google có cơ hội (website trước) và sản phẩm bán chạy
                90 ngày (Facebook và video trước). Chỉ lưu nội bộ, không đăng gì. Video: mỗi mục có bản giao kịch bản để dán vào skill
                video; app Marketing (quyền &quot;Đọc kế hoạch video&quot;) đọc kế hoạch, anh tải video thành phẩm lên app để đăng. Zalo OA:
                app Marketing đọc các bài OA cùng quyền đó, soạn bài, anh duyệt trong app; bài đánh dấu broadcast được gửi tới người
                quan tâm OA sau khi anh duyệt đợt (chia đều các tuần). Bài Google cũng do app viết, anh duyệt trước, tới ngày app tự đăng.
              </p>
            </form>
          </section>
        </>
      ) : null}
    </main>
  );
}

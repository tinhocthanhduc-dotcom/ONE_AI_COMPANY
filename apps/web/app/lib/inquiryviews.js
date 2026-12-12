import { SOURCES, STAGES, nextStages } from "./inquiries.mjs";

// ONE-098: the form to record an inquiry (operator+), used on /inquiries and /my.
export function InquiryForm({ back }) {
  return (
    <details className="quick">
      <summary className="btn">Ghi khách hỏi</summary>
      <form method="post" action="/actions/inquiries" className="my-act">
        <input type="hidden" name="op" value="add" />
        <input type="hidden" name="back" value={back} />
        <label>Tên khách / doanh nghiệp <input name="name" required maxLength={200} /></label>
        <label>Số điện thoại <input name="phone" inputMode="tel" maxLength={20} /></label>
        <label>MST (nếu có) <input name="tax_code" inputMode="numeric" maxLength={14} /></label>
        <label>Nguồn <select name="source" required>{Object.entries(SOURCES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>
        <label>Chi tiết nguồn (VD tên người giới thiệu, từ khóa) <input name="source_detail" maxLength={100} /></label>
        <label>Mã khách đọc (mã chiến dịch, VD TD136X) <input name="campaign_code" maxLength={40} autoCapitalize="characters" /></label>
        <label>Khách cần gì <input name="need" maxLength={1000} /></label>
        <button type="submit" className="btn">Ghi và giao Việc</button>
        <small>Cần số điện thoại hoặc MST.</small>
      </form>
    </details>
  );
}

// ONE-126: fill in the phone / tax code (open by default when the inquiry has neither, e.g. from Messenger).
export function ContactForm({ id, missing, back }) {
  return (
    <details open={missing}>
      <summary className="btn btn-quiet">{missing ? "Thêm SĐT/MST" : "Sửa SĐT/MST"}</summary>
      <form method="post" action="/actions/inquiries" className="my-act">
        <input type="hidden" name="op" value="contact" />
        <input type="hidden" name="inquiry_id" value={id} />
        <input type="hidden" name="back" value={back} />
        <label>Số điện thoại <input name="phone" inputMode="tel" maxLength={20} /></label>
        <label>MST <input name="tax_code" inputMode="numeric" maxLength={14} /></label>
        <button type="submit" className="btn btn-quiet">Lưu</button>
      </form>
    </details>
  );
}

// Forward stage buttons of one inquiry ("lost" asks for a reason).
export function StageForms({ id, stage, back }) {
  const next = nextStages(stage);
  if (!next.length) return null;
  return (
    <div className="my-actions">
      {next.filter((s) => s !== "lost").map((s) => (
        <form key={s} method="post" action="/actions/inquiries" className="my-act">
          <input type="hidden" name="op" value="stage" />
          <input type="hidden" name="inquiry_id" value={id} />
          <input type="hidden" name="back" value={back} />
          <input type="hidden" name="stage" value={s} />
          <button type="submit" className={s === "won" ? "btn" : "btn btn-quiet"}>{STAGES[s]}</button>
        </form>
      ))}
      <details>
        <summary className="btn btn-quiet">Không mua</summary>
        <form method="post" action="/actions/inquiries" className="my-act">
          <input type="hidden" name="op" value="stage" />
          <input type="hidden" name="inquiry_id" value={id} />
          <input type="hidden" name="back" value={back} />
          <input type="hidden" name="stage" value="lost" />
          <label>Lý do (bắt buộc) <input name="lost_reason" required maxLength={300} /></label>
          <button type="submit" className="btn btn-quiet">Ghi không mua</button>
        </form>
      </details>
    </div>
  );
}

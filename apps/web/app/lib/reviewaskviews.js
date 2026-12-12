import { RESULTS } from "./reviewasks.mjs";

// ONE-101: result forms of one review/referral ask.
// ONE-141: part="main" gives the main result only, part="more" the others (for the "Khác" menu).
export function AskForms({ id, back, part }) {
  // ONE-141: without a part, the main button first and the rest under "Khác" (same pattern as Việc của tôi).
  if (!part) return <MoreRow main={<AskForms id={id} back={back} part="main" />} more={<AskForms id={id} back={back} part="more" />} />;
  return (
    <>
      {part !== "more" ? <details>
        <summary className="btn">Đã hỏi khách</summary>
        <form method="post" action="/actions/reviews" className="my-act">
          <input type="hidden" name="op" value="result" />
          <input type="hidden" name="ask_id" value={id} />
          <input type="hidden" name="back" value={back} />
          <input type="hidden" name="result" value="asked" />
          <label><input type="checkbox" name="reviewed" value="1" /> Khách đã đánh giá trên Google</label>
          <label>Ghi chú <input name="note" maxLength={300} /></label>
          <fieldset>
            <legend>Người được giới thiệu (nếu có)</legend>
            <label>Tên <input name="ref_name" maxLength={200} /></label>
            <label>SĐT <input name="ref_phone" maxLength={20} inputMode="tel" /></label>
            <label>MST <input name="ref_tax_code" maxLength={20} /></label>
            <label>Cần gì <input name="ref_need" maxLength={1000} /></label>
          </fieldset>
          <button type="submit" className="btn">Ghi</button>
        </form>
      </details> : null}
      {part === "main" ? null : ["declined", "unreachable"].map((k) => (
        <details key={k}>
          <summary className="btn btn-quiet">{RESULTS[k]}</summary>
          <form method="post" action="/actions/reviews" className="my-act">
            <input type="hidden" name="op" value="result" />
            <input type="hidden" name="ask_id" value={id} />
            <input type="hidden" name="back" value={back} />
            <input type="hidden" name="result" value={k} />
            <label>Lý do (bắt buộc) <input name="note" required maxLength={300} /></label>
            <button type="submit" className="btn btn-quiet">Ghi</button>
          </form>
        </details>
      ))}
    </>
  );
}

function MoreRow({ main, more }) {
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

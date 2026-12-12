import { RESULTS } from "./prospects.mjs";

// ONE-100: result buttons of one business being called or visited.
// ONE-141: part="main" gives the main result only, part="more" the others (for the "Khác" menu).
export function ResultForms({ id, back, part }) {
  // ONE-141: without a part, the main button first and the rest under "Khác" (same pattern as Việc của tôi).
  if (!part) return <MoreRow main={<ResultForms id={id} back={back} part="main" />} more={<ResultForms id={id} back={back} part="more" />} />;
  return (
    <>
      {part !== "more" ? <details>
        <summary className="btn">Quan tâm</summary>
        <form method="post" action="/actions/prospects" className="my-act">
          <input type="hidden" name="op" value="result" />
          <input type="hidden" name="prospect_id" value={id} />
          <input type="hidden" name="back" value={back} />
          <input type="hidden" name="result" value="interested" />
          <label>Khách cần gì (nếu DN chưa có SĐT/MST trong danh sách, hỏi và ghi vào đây để ghép được đơn đầu) <input name="note" maxLength={300} /></label>
          <button type="submit" className="btn">Chuyển thành khách hỏi</button>
        </form>
      </details> : null}
      {part === "main" ? null : Object.entries(RESULTS).filter(([k]) => k !== "interested").map(([k, v]) => (
        <details key={k}>
          <summary className="btn btn-quiet">{v}</summary>
          <form method="post" action="/actions/prospects" className="my-act">
            <input type="hidden" name="op" value="result" />
            <input type="hidden" name="prospect_id" value={id} />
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

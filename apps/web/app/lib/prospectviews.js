import { RESULTS } from "./prospects.mjs";

// ONE-100: result buttons of one business being called or visited.
export function ResultForms({ id, back }) {
  return (
    <div className="my-actions">
      <details>
        <summary className="btn">Quan tâm</summary>
        <form method="post" action="/actions/prospects" className="my-act">
          <input type="hidden" name="op" value="result" />
          <input type="hidden" name="prospect_id" value={id} />
          <input type="hidden" name="back" value={back} />
          <input type="hidden" name="result" value="interested" />
          <label>Khách cần gì (nếu DN chưa có SĐT/MST trong danh sách, hỏi và ghi vào đây để ghép được đơn đầu) <input name="note" maxLength={300} /></label>
          <button type="submit" className="btn">Chuyển thành khách hỏi</button>
        </form>
      </details>
      {Object.entries(RESULTS).filter(([k]) => k !== "interested").map(([k, v]) => (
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
    </div>
  );
}

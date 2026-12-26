import { MAX_WORDING, shown } from "../lib/wordings.mjs";

function Post({ op, fields, children, className }) {
  return (
    <form method="post" action="/actions/ai-staff" className={className}>
      <input type="hidden" name="op" value={op} />
      <input type="hidden" name="part" value="words" />
      {Object.entries(fields).map(([k, v]) => <input key={k} type="hidden" name={k} value={v} />)}
      {children}
    </form>
  );
}

function Change({ w }) {
  return (
    <dl className="word-change">
      <div><dt>Đang viết</dt><dd>{shown(w.from)}</dd></div>
      <div><dt>Đổi thành</dt><dd>{shown(w.to) || "(bỏ câu này)"}</dd></div>
    </dl>
  );
}

function Edit({ value, label }) {
  return <textarea name="after" className="draft-body" rows={3} maxLength={MAX_WORDING} defaultValue={shown(value)} aria-label={label} />;
}

// ONE-229: changes ONE proposes from the messages the owner rewrote; nothing changes until he presses "Dùng cho tin sau".
export function Wordings({ view, ruleRunning }) {
  const none = view.templates.filter((t) => !t.sentences.length).map((t) => t.title);
  return (
    <section aria-label="Mẫu tin AI soạn">
      <p>Anh/chị sửa cùng một câu cho từ 3 khách thì ONE đề xuất sửa mẫu ở đây. Anh/chị bấm dùng thì mới áp dụng, chỉ cho tin soạn sau đó. Chữ trong ngoặc vuông như [tên khách] là chỗ ONE tự điền.</p>
      {ruleRunning ? <p className="note-warn"><strong>Đang có quy tắc tự quyền nhắc nợ.</strong> Đổi mẫu nhắc nợ thì quy tắc tự dừng; anh/chị tạo và duyệt lại quy tắc với mẫu mới.</p> : null}
      {view.proposed.length === 0 ? <p className="empty">Chưa có đề xuất nào.</p> : (
        <ul className="my-cards">
          {view.proposed.map((w) => (
            <li key={w.id} className="my-card">
              <div className="my-card-top"><h3 className="my-card-title">{w.title}</h3><span className="due due-today">Anh/chị đã sửa vậy cho {Number(w.seen) || 0} khách</span></div>
              <Change w={w} />
              <div className="my-actions">
                <Post op="wording-use" fields={{ wording: w.id, after: shown(w.to) }}><button type="submit" className="btn">Dùng cho tin sau</button></Post>
                <Post op="wording-off" fields={{ wording: w.id }}><button type="submit" className="btn btn-quiet">Không dùng</button></Post>
                <details>
                  <summary className="btn btn-quiet">Sửa lại rồi dùng</summary>
                  <Post op="wording-use" fields={{ wording: w.id }}>
                    <Edit value={w.to} label={`Câu mới: ${w.title}`} />
                    <div className="draft-edit-actions"><button type="submit" className="btn">Dùng câu này</button></div>
                  </Post>
                </details>
              </div>
            </li>
          ))}
        </ul>
      )}
      <h2>Mẫu đang dùng</h2>
      <ul className="my-cards">
        {view.templates.filter((t) => t.sentences.length || t.dropped || t.active.length + t.off.length).map((t) => (
          <li key={t.key} className="my-card">
            <h3 className="my-card-title">{t.title}</h3>
            {t.dropped ? <p className="note-warn">30 ngày qua anh/chị tự làm {t.dropped.skipped} tin, chỉ gửi {t.dropped.sent} tin loại này. Nên xem lại mẫu.</p> : null}
            {t.sentences.length === 0 ? null : (
              <>
                <p>{shown(t.sentences.join(" "))}</p>
                <details className="quick">
                  <summary className="btn btn-quiet">Sửa mẫu</summary>
                  <p><small>Sửa từng câu; để trống là bỏ câu đó. Dùng được: {t.slots.join(", ")}. Không ghi số tiền, ngày, số điện thoại hay link bằng tay.</small></p>
                  {t.sentences.map((s, i) => (
                    <Post key={`${i}-${s}`} op="wording-edit" fields={{ template: t.key, before: s }} className="word-edit">
                      <Edit value={s} label={`${t.title}, câu ${i + 1}`} />
                      <button type="submit" className="btn btn-quiet">Lưu câu {i + 1}</button>
                    </Post>
                  ))}
                </details>
              </>
            )}
            {t.active.length + t.off.length ? (
              <details className="quick">
                <summary className="btn btn-quiet">Câu đã đổi ({t.active.length} đang dùng)</summary>
                <ul className="word-list">
                  {[...t.active, ...t.off].map((w) => (
                    <li key={w.id}>
                      <Change w={w} />
                      {w.status === "active"
                        ? <Post op="wording-off" fields={{ wording: w.id }}><button type="submit" className="btn btn-quiet">Bỏ, về câu cũ</button></Post>
                        : <Post op="wording-use" fields={{ wording: w.id, after: shown(w.to) }}><button type="submit" className="btn btn-quiet">Dùng câu này</button></Post>}
                    </li>
                  ))}
                </ul>
              </details>
            ) : null}
          </li>
        ))}
      </ul>
      {none.length ? <p className="row-meta">Chưa có tin nào để xem mẫu: {none.join(", ")}.</p> : null}
    </section>
  );
}

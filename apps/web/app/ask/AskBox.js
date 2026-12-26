"use client";
import Link from "next/link";
import { useRef, useState } from "react";
import { EXAMPLES, answerView, errorText } from "../lib/askview.mjs";

function Chips({ items, onPick, busy }) {
  return <div className="chips">{items.map((s) => <button key={s} type="button" className="chip" disabled={busy} onClick={() => onPick(s)}>{s}</button>)}</div>;
}

function Answer({ item, onPick, busy }) {
  const { question, view, error } = item;
  if (error) return <section className="panel rev-block"><p className="row-meta">Hỏi: {question}</p><p role="alert">{error}</p></section>;
  if (!view.understood) {
    return (
      <section className="panel rev-block">
        <p className="row-meta">Hỏi: {question}</p>
        <p>ONE chưa hiểu câu này nên không đoán. Có phải anh/chị muốn hỏi:</p>
        <Chips items={view.suggestions} onPick={onPick} busy={busy} />
      </section>
    );
  }
  return (
    <section className="panel rev-block" aria-label={view.title}>
      <div className="panel-head"><h2>{view.title}</h2></div>
      <p className="row-meta">Hỏi: {question}</p>
      {view.lines.map((l) => <p key={l}>{l}</p>)}
      {view.rows.length ? (
        <ol className="ask-rows">{view.rows.map((r, i) => <li key={i}><span>{r.name}</span> <strong>{r.value}</strong></li>)}</ol>
      ) : null}
      {view.more ? <p className="row-meta">Còn {view.more} dòng nữa.</p> : null}
      {view.note ? <p className="row-meta">{view.note}</p> : null}
      {view.stale ? <p className="note-warn">Dữ liệu đã cũ hơn 24 giờ. <Link href="/sources">Xem nguồn dữ liệu</Link>.</p> : null}
      <p className="row-meta">{view.source}{view.source && view.href ? " · " : ""}{view.href ? <Link href={view.href}>Xem chi tiết</Link> : null}</p>
    </section>
  );
}

// ONE-228: the newest answer stays on top; nothing is kept after leaving the page.
export function AskBox() {
  const [question, setQuestion] = useState("");
  const [items, setItems] = useState([]);
  const [busy, setBusy] = useState(false);
  const count = useRef(0);

  async function ask(value) {
    const q = value.trim();
    if (!q || busy) return;
    setBusy(true);
    let item;
    try {
      const r = await fetch("/actions/ask", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ question: q }) });
      const view = r.ok ? answerView(await r.json()) : null;
      item = view ? { view } : { error: errorText(r.status) };
    } catch {
      item = { error: errorText(0) };
    }
    count.current += 1;
    const id = count.current;
    setItems((old) => [{ id, question: q, ...item }, ...old].slice(0, 10));
    setQuestion("");
    setBusy(false);
  }

  return (
    <>
      <form className="ask-form" onSubmit={(e) => { e.preventDefault(); ask(question); }}>
        <label htmlFor="ask-question" className="sr-only">Câu hỏi</label>
        <input id="ask-question" value={question} onChange={(e) => setQuestion(e.target.value)} maxLength={200} autoComplete="off" enterKeyHint="send" placeholder="Ví dụ: tháng này ai nợ nhiều nhất" />
        <button type="submit" disabled={busy || !question.trim()}>{busy ? "Đang tính…" : "Hỏi"}</button>
      </form>
      <Chips items={EXAMPLES} onPick={ask} busy={busy} />
      <div aria-live="polite" className="ask-answers">{items.map((i) => <Answer key={i.id} item={i} onPick={ask} busy={busy} />)}</div>
    </>
  );
}

"use client";
import { useState } from "react";

// ONE-139: copy a message the owner sends himself (Zalo, SMS). Plain text only; nothing leaves the page.
// ONE-148: with sourceId, copies what is in that box now (the owner may have edited it without saving).
export function CopyButton({ value, sourceId, label = "Sao chép", className = "btn btn-quiet" }) {
  const [done, setDone] = useState(false);
  async function copy() {
    try {
      const box = sourceId ? document.getElementById(sourceId) : null;
      const current = box && typeof box.value === "string" ? box.value : value;
      await navigator.clipboard.writeText(typeof current === "string" ? current : "");
      setDone(true);
      setTimeout(() => setDone(false), 2000);
    } catch {
      setDone(false);
    }
  }
  return <button type="button" className={className} onClick={copy} aria-live="polite">{done ? "Đã chép" : label}</button>;
}

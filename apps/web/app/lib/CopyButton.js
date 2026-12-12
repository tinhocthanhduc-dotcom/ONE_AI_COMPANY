"use client";
import { useState } from "react";

// ONE-138: copy a message the owner sends himself (Zalo, SMS). Plain text only; nothing leaves the page.
export function CopyButton({ value, label = "Sao chép" }) {
  const [done, setDone] = useState(false);
  async function copy() {
    try {
      await navigator.clipboard.writeText(typeof value === "string" ? value : "");
      setDone(true);
      setTimeout(() => setDone(false), 2000);
    } catch {
      setDone(false);
    }
  }
  return <button type="button" className="btn btn-quiet" onClick={copy} aria-live="polite">{done ? "Đã chép" : label}</button>;
}

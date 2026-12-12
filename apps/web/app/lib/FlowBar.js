"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useRef } from "react";
import { centerScroll, flowFor } from "./flows.mjs";

// Client only to know the current page (like NavLinks); the visible hrefs come from the server menu.
export function FlowBar({ hrefs }) {
  const flow = flowFor(usePathname() || "/", hrefs);
  const list = useRef(null);
  const current = useRef(null);
  const at = flow ? flow.steps.find((s) => s.current)?.href : null;
  // On a phone the step list scrolls sideways: show the current step by moving only the list's own scrollLeft.
  // Never move the page itself: that would undo a #anchor link (review #280 M1).
  useEffect(() => {
    const ol = list.current;
    const li = current.current;
    if (!ol || !li) return;
    const left = centerScroll(ol.clientWidth, ol.scrollWidth, li.offsetLeft - ol.offsetLeft, li.offsetWidth);
    if (left !== null) ol.scrollLeft = left;
  }, [at]);
  if (!flow) return null;
  return (
    <nav className="flow" aria-label={`Luồng ${flow.title}`}>
      <span className="flow-title">{flow.title}</span>
      <ol ref={list}>
        {flow.steps.map((s) => (
          <li key={s.href}>
            {s.current ? <span aria-current="step" ref={current}>{s.label}</span> : <Link href={s.href}>{s.label}</Link>}
          </li>
        ))}
      </ol>
      {flow.next ? <Link href={flow.next.href} className="flow-next">Bước tiếp: {flow.next.label} ›</Link> : null}
    </nav>
  );
}

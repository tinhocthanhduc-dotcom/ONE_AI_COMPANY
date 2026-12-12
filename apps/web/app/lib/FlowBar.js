"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { flowFor } from "./flows.mjs";

// Client only to know the current page (like NavLinks); the visible hrefs come from the server menu.
export function FlowBar({ hrefs }) {
  const flow = flowFor(usePathname() || "/", hrefs);
  if (!flow) return null;
  return (
    <nav className="flow" aria-label={`Luồng ${flow.title}`}>
      <span className="flow-title">{flow.title}</span>
      <ol>
        {flow.steps.map((s) => (
          <li key={s.href}>
            {s.current ? <span aria-current="step">{s.label}</span> : <Link href={s.href}>{s.label}</Link>}
          </li>
        ))}
      </ol>
      {flow.next ? <Link href={flow.next.href} className="flow-next">Bước tiếp: {flow.next.label} ›</Link> : null}
    </nav>
  );
}

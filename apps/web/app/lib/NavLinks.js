"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect } from "react";
import { activeHref } from "./nav.mjs";

// ONE-135: small line icons for the group headings (inline SVG: CSP allows no icon font or remote image).
const ICONS = {
  home: "M3 10.5 12 4l9 6.5M5.5 9v10h13V9M10 19v-5h4v5",
  check: "M4 5h16v14H4zM8 12l3 3 5-6",
  sales: "M4 19V9m6 10V5m6 14v-7m4 7H2",
  people: "M9 11a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM3 19c0-3 2.7-5 6-5s6 2 6 5M16 5.5a3 3 0 0 1 0 5.5M18 14c2 .6 3 2.4 3 5",
  megaphone: "M3 10v4h3l7 4V6L6 10H3zM16 9a3 3 0 0 1 0 6M19 7a6 6 0 0 1 0 10",
  bot: "M6 8h12v10H6zM12 4v4M9 12.5h.01M15 12.5h.01M9.5 15.5h5M3 12v3M21 12v3",
  book: "M5 4h11a3 3 0 0 1 3 3v13H8a3 3 0 0 1-3-3zM5 17a3 3 0 0 1 3-3h11",
  box: "M4 8l8-4 8 4v8l-8 4-8-4zM4 8l8 4 8-4M12 12v8",
  gear: "M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM12 2v3m0 14v3M4.9 4.9l2.1 2.1m10 10 2.1 2.1M2 12h3m14 0h3M4.9 19.1 7 17m10-10 2.1-2.1",
};

function Icon({ name }) {
  const d = ICONS[name];
  if (!d) return null;
  return (
    <svg className="nav-icon" viewBox="0 0 24 24" width="18" height="18" aria-hidden="true" focusable="false"
      fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"><path d={d} /></svg>
  );
}

// Client only for the current-page highlight; the groups come from the server (navGroups).
// Each group is a <details>: the group of the current page and the daily groups start open, the rest fold away.
export function NavLinks({ groups }) {
  const pathname = usePathname() || "/";
  const current = activeHref(pathname, groups.flatMap((g) => g.items.map((i) => i.href)));
  // ONE-136 (review #288 I2): on a phone the menu is a dropdown, so only the current page's group starts open.
  useEffect(() => {
    if (!window.matchMedia("(max-width: 900px)").matches) return;
    for (const el of document.querySelectorAll("nav.side details.nav-group[data-daily]")) {
      if (!el.querySelector('[aria-current="page"]')) el.open = false;
    }
  }, [current]);
  return groups.map((g) => {
    const here = g.items.some((i) => i.href === current);
    return (
      <details className="nav-group" key={g.title} open={g.open || here} data-daily={g.open ? "" : undefined}>
        <summary className={here ? "nav-group-title here" : "nav-group-title"}><Icon name={g.icon} /><span>{g.title}</span></summary>
        <div className="nav-items">
          {g.items.map((i) => (
            <Link key={i.href} href={i.href} className="nav-link" aria-current={i.href === current ? "page" : undefined}>{i.label}</Link>
          ))}
        </div>
      </details>
    );
  });
}

"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { activeHref } from "./nav.mjs";

// Client only for the current-page highlight; the groups come from the server (navGroups).
export function NavLinks({ groups }) {
  const pathname = usePathname() || "/";
  const current = activeHref(pathname, groups.flatMap((g) => g.items.map((i) => i.href)));
  return groups.map((g) => (
    <div className="nav-group" key={g.title}>
      <p className="nav-group-title">{g.title}</p>
      {g.items.map((i) => (
        <Link key={i.href} href={i.href} className="nav-link" aria-current={i.href === current ? "page" : undefined}>{i.label}</Link>
      ))}
    </div>
  ));
}

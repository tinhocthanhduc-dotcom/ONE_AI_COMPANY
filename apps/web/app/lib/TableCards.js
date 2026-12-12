"use client";
import { usePathname } from "next/navigation";
import { useEffect } from "react";

// ONE-137: on a phone, a table with a header row and 5+ columns shows each row as a card ("Label: value").
// The CSS needs each cell's column name, so copy the header text into data-label once the page is shown.
// The card layout changes the CSS display of the table, which drops table semantics in some screen
// readers, so the explicit ARIA roles keep rows, cells and column headers announced as a table.
function label() {
  for (const table of document.querySelectorAll("main table")) {
    const head = table.tHead?.rows[0];
    // Narrow tables (up to 4 columns) still fit a phone as a table; only wider ones become cards,
    // unless the table asks for cards (data-cards: rows with action buttons, ONE-144).
    if (!head || (head.cells.length < 5 && !table.hasAttribute("data-cards"))) continue;
    const labels = [...head.cells].map((c) => c.textContent.trim());
    table.classList.add("cards");
    table.setAttribute("role", "table");
    for (const section of [table.tHead, ...table.tBodies]) section.setAttribute("role", "rowgroup");
    for (const row of table.rows) {
      row.setAttribute("role", "row");
      let col = 0;
      for (const cell of row.cells) {
        if (row.parentElement === table.tHead) cell.setAttribute("role", "columnheader");
        else {
          cell.setAttribute("role", cell.tagName === "TH" ? "rowheader" : "cell");
          if (labels[col]) cell.dataset.label = labels[col];
        }
        col += cell.colSpan || 1;
      }
    }
  }
}

// Label once the page is shown, and again whenever the page content changes without a new path
// (a filter like ?days=7 or another month re-renders the rows in place: review #292 L1).
// Only added/removed nodes are watched, so setting labels here never triggers the observer again.
export function TableCards() {
  const pathname = usePathname();
  useEffect(() => {
    label();
    const main = document.querySelector("main");
    if (!main) return undefined;
    const watch = new MutationObserver(() => label());
    watch.observe(main, { childList: true, subtree: true });
    return () => watch.disconnect();
  }, [pathname]);
  return null;
}

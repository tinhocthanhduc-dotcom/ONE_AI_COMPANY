// ONE-141: action rows on Việc của tôi / Đội agent / Đánh giá: 1–2 main buttons, the rest under "Khác".
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const read = (p) => readFileSync(new URL(p, import.meta.url), "utf8");
const my = read("./app/my/page.js");
const agents = read("./app/agents/page.js");
const inq = read("./app/lib/inquiryviews.js");
const pro = read("./app/lib/prospectviews.js");
const ask = read("./app/lib/reviewaskviews.js");
const css = read("./app/globals.css");

test("NC-141-01 Việc của tôi: one action row with a Khác menu, decline always under Khác", () => {
  assert.match(my, /function CaseActions\(/);
  assert.match(my, /<details className="more">\s*<summary className="btn btn-quiet">Khác<\/summary>/);
  assert.match(my, /more\.push\(\s*<details key="decline">\s*<summary className="btn btn-quiet">Không làm được/);
  // A case not yet accepted shows only "Nhận việc" as main button.
  assert.match(my, /if \(!c\.accepted\) \{\s*main\.push\(<Act key="accept"/);
});

test("NC-141-02 shared forms split main and more by part", () => {
  for (const [name, src] of [["inquiry", inq], ["prospect", pro], ["review", ask]]) {
    assert.match(src, /part === "main"|part !== "more"/, name);
    assert.match(src, /<MoreRow /, name);
  }
  // Việc của tôi keeps the SĐT/MST form closed (its button is already in the row).
  assert.match(my, /<ContactForm [^>]*open=\{false\}/);
});

test("NC-141-03 Đội agent: one row each, model and pause under Thay đổi, Bật lại visible", () => {
  assert.match(agents, /className="row agent-row"/);
  assert.match(agents, /<details className="agent-edit">\s*<summary className="btn btn-quiet">Thay đổi/);
  assert.match(agents, /admin && !active \? statusForm/);
  assert.doesNotMatch(agents, /<table/);
});

test("NC-141-04 CSS: fold-outs have no box until opened; review link field fits a phone", () => {
  assert.match(css, /\.my-actions details \{ background: none; border: 0;/);
  assert.match(css, /details\.more\[open\] \{ flex: 1 1 100%;/);
  assert.match(css, /form\.review-link input \{ width: 26em; max-width: 100%; \}/);
});

test("NC-144-01 Đánh giá: the list becomes cards on a phone so the Khác menu is not cut off", () => {
  const reviews = read("./app/reviews/page.js");
  const cards = read("./app/lib/TableCards.js");
  assert.match(reviews, /<table data-cards="">/);
  assert.match(cards, /head\.cells\.length < 5 && !table\.hasAttribute\("data-cards"\)/);
  assert.match(css, /td \.my-actions, td \.more-list, td \.more-list > details \{ max-width: 100%; min-width: 0; \}/);
});

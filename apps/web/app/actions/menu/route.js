import { formAction } from "../../lib/action.mjs";
import { oneOf } from "../../lib/forms.mjs";
import { MENU_COOKIE } from "../../lib/nav.mjs";

// ONE-230: this browser shows the short menu or the whole one. A display choice only; nothing goes to the API.
export const POST = formAction(async ({ form }) => {
  const menu = oneOf(form, "menu", ["gon", "du"]);
  if (!menu) return { back: "/", error: "input" };
  return { back: "/", ok: menu === "gon" ? "menu_short" : "menu_full", cookie: { name: MENU_COOKIE, value: menu } };
});

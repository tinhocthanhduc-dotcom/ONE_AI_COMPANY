import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import { cache } from "react";
import { apiGet, SESSION_COOKIE } from "./api.mjs";

// One request per path and page render (the menu and the page both read /me).
// Server-only: fetch from the API with the caller's session; no session or 401 → login page.
export const load = cache(async function load(path) {
  const token = (await cookies()).get(SESSION_COOKIE)?.value;
  const result = await apiGet(path, token);
  if (result.status === 401) redirect("/login");
  return result;
});

import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import { apiGet, SESSION_COOKIE } from "./api.mjs";

// Server-only: fetch from the API with the caller's session; no session or 401 → login page.
export async function load(path) {
  const token = (await cookies()).get(SESSION_COOKIE)?.value;
  const result = await apiGet(path, token);
  if (result.status === 401) redirect("/login");
  return result;
}

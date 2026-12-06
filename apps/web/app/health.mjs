export async function apiOnline(url, fetcher = fetch) {
  try {
    const response = await fetcher(`${url}/health`, { cache: "no-store", signal: AbortSignal.timeout(3000) });
    const body = await response.json();
    return response.ok && body.status === "ok";
  } catch {
    return false;
  }
}

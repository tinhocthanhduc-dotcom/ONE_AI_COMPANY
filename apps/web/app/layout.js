import { connection } from "next/server";

export const metadata = { title: "ONE AI COMPANY" };

// Render every page per request so Next.js can attach the CSP nonce from proxy.js.
export default async function Layout({ children }) {
  await connection();
  return <html lang="vi"><body>{children}</body></html>;
}

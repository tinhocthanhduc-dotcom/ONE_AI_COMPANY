import Link from "next/link";
import { connection } from "next/server";
import { BRAND_NAME } from "./lib/brand.mjs";

export const metadata = { title: BRAND_NAME };

// Render every page per request so Next.js can attach the CSP nonce from proxy.js.
export default async function Layout({ children }) {
  await connection();
  return <html lang="vi"><body><header><Link href="/"><strong>{BRAND_NAME}</strong></Link></header>{children}</body></html>;
}

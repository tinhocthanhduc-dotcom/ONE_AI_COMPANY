import Link from "next/link";
import { connection } from "next/server";
import { BRAND_NAME } from "./lib/brand.mjs";
import "@fontsource/be-vietnam-pro/vietnamese-400.css";
import "@fontsource/be-vietnam-pro/latin-400.css";
import "@fontsource/be-vietnam-pro/vietnamese-600.css";
import "@fontsource/be-vietnam-pro/latin-600.css";
import "@fontsource/be-vietnam-pro/vietnamese-700.css";
import "@fontsource/be-vietnam-pro/latin-700.css";
import "./globals.css";

export const metadata = { title: BRAND_NAME };

// Render every page per request so Next.js can attach the CSP nonce from proxy.js.
export default async function Layout({ children }) {
  await connection();
  return <html lang="vi"><body><header><Link href="/"><strong>{BRAND_NAME}</strong></Link></header>{children}</body></html>;
}

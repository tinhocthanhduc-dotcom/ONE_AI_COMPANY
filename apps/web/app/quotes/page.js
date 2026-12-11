import { SalesFunnel } from "../lib/SalesFunnel.js";

export const dynamic = "force-dynamic";

// ONE-114: quotes (P2) for every client of ONE.
export default function Quotes({ searchParams }) {
  return <SalesFunnel kind="quote" searchParams={searchParams} />;
}

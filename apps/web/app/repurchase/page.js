import { SalesFunnel } from "../lib/SalesFunnel.js";

export const dynamic = "force-dynamic";

// ONE-114: old customers due to buy again (P1) for every client of ONE.
export default function Repurchase({ searchParams }) {
  return <SalesFunnel kind="repurchase" searchParams={searchParams} />;
}

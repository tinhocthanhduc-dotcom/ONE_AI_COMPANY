import { FILES, sampleFile } from "../../lib/start.mjs";

// ONE-231: the sample file of one kind of data: only the column names, no data of anyone.
export function GET(request) {
  const entity = new URL(request.url).searchParams.get("loai");
  const body = FILES.includes(entity) ? sampleFile(entity) : null;
  if (!body) return new Response("Không có mẫu này", { status: 404, headers: { "content-type": "text/plain; charset=utf-8" } });
  return new Response(body, { status: 200, headers: { "content-type": "text/csv; charset=utf-8",
    "content-disposition": `attachment; filename="mau-${entity}.csv"`, "x-content-type-options": "nosniff" } });
}

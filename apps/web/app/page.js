import Link from "next/link";
import { apiOnline } from "./health.mjs";
import { BRAND_NAME } from "./lib/brand.mjs";
export const dynamic = "force-dynamic";

export default async function Home() {
  const online = await apiOnline(process.env.API_URL || "http://localhost:8000");
  return <main><h1>{BRAND_NAME}</h1><p>API: {online ? "Đang phản hồi" : "Không kết nối được hoặc phản hồi không hợp lệ"}</p><p>Trạng thái tại thời điểm tải trang. Health chỉ kiểm tra tiến trình API, không kiểm tra cơ sở dữ liệu.</p><p><Link href="/tasks">Xem task và báo cáo agent</Link></p></main>;
}

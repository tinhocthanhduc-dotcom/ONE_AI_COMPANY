import { Nav } from "../lib/messages.js";
import { PageHead } from "../lib/PageParts.js";
import { load } from "../lib/session.js";
import { AskBox } from "./AskBox.js";

export const dynamic = "force-dynamic";

// ONE-228: questions in plain words, answered from the synced data.
export default async function Ask() {
  const me = await load("/me");
  const role = me.body?.role;
  const nav = <Nav role={role} ledger={me.body?.ledger === true} sales={me.body?.sales_model} />;
  if (role !== "admin" && role !== "owner") {
    return <main>{nav}<h1>Hỏi ONE</h1><p role="alert">Chỉ admin và chủ xem được trang này.</p></main>;
  }
  return (
    <main>
      {nav}
      <PageHead title="Hỏi ONE" intro="Gõ câu hỏi như đang nhắn tin. ONE tính số từ dữ liệu đã đọc về, không đoán và không dùng AI để tính." />
      <AskBox />
    </main>
  );
}

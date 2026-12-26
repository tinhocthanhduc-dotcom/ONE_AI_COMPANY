// ONE-228: Hỏi ONE. The API picks the question from its fixed catalogue and computes every figure; the page only shows them.
import { NextResponse } from "next/server.js";
import { SESSION_COOKIE, apiPost, validToken } from "./api.mjs";
import { forwardIpHeader } from "./clientip.mjs";
import { sameOrigin } from "./origin.mjs";

export async function askAction(request, post = apiPost) {
  if (!sameOrigin(request)) return NextResponse.json({ error: "forbidden" }, { status: 403 });
  const token = request.cookies.get(SESSION_COOKIE)?.value;
  if (!validToken(token)) return NextResponse.json({ error: "session" }, { status: 401 });
  let question;
  try {
    question = (await request.json())?.question;
  } catch {
    question = null;
  }
  if (typeof question !== "string" || !question.trim() || question.trim().length > 200) {
    return NextResponse.json({ error: "input" }, { status: 422 });
  }
  const r = await post("/org/ask", token, { question: question.trim() }, { headers: forwardIpHeader(request.headers) });
  return r.status === 200 ? NextResponse.json(r.body) : NextResponse.json({ error: "api" }, { status: r.status });
}

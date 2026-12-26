import { askAction } from "../../lib/ask.mjs";

// ONE-228: one question, one JSON answer. Read only; the question is not stored.
export async function POST(request) {
  return askAction(request);
}

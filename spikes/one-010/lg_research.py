"""Prototype LangGraph: agent Research 2 bước + điểm dừng chờ người duyệt.

plan (model) -> approve_plan (interrupt, chờ người) -> report (model) -> END

* Mọi lần gọi model đi qua one_controls.guarded_call_sync (reserve trước, settle sau).
* Retry chỉ cho output sai schema, tối đa MAX_ATTEMPTS lần/bước; timeout và
  usage_unknown KHÔNG retry (dừng run). LangGraph không tự retry node nếu không
  khai báo RetryPolicy.
* Checkpoint lưu bằng OrgScopedPostgresSaver (schema agent_state, RLS theo org).
* Output model không tin cậy: proposed_actions chỉ thành outbound_action chờ duyệt.
"""
from __future__ import annotations

import argparse
import json
import os
from typing import Any, TypedDict
from uuid import UUID

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import ValidationError

import one_controls as one
from fake_provider import FakeProvider
from lg_checkpoint_rls import (
    CrossTenantThread,
    OrgScopedPostgresSaver,
    app_connection,
    thread_id_for,
)

MAX_ATTEMPTS = 2
TIMEOUT_S = 0.5
ESTIMATE_VND = 2_000


class State(TypedDict, total=False):
    topic: str
    plan: dict[str, Any]
    approval: dict[str, Any]
    report: dict[str, Any]
    status: str


def _ctx(bound_org: UUID, config: dict[str, Any]) -> tuple[UUID, str, int]:
    """Tenant duy nhất là org đã gắn vào saver (lấy từ phiên đã xác thực).

    config chỉ mang run_id/attempt; nếu config có organization_id hoặc thread_id
    không khớp org của saver thì từ chối, để ledger/audit/outbound và checkpoint
    không bao giờ thuộc hai tenant khác nhau.
    """
    c = config["configurable"]
    claimed = c.get("organization_id")
    if claimed is not None and str(claimed) != str(bound_org):
        raise CrossTenantThread("configurable.organization_id khác org của saver")
    if not str(c.get("thread_id", "")).startswith(f"{bound_org}:"):
        raise CrossTenantThread("thread_id không thuộc org của saver")
    return bound_org, c["run_id"], int(c["attempt"])


def build_graph(provider: FakeProvider, saver: OrgScopedPostgresSaver):
    bound_org = saver.organization_id

    def call_structured(config, step: str, prompt: str, schema):
        org, run_id, attempt = _ctx(bound_org, config)
        last_err: Exception | None = None
        for n in range(MAX_ATTEMPTS):
            call_id = f"{run_id}:a{attempt}:{step}:{n}"
            comp = one.guarded_call_sync(org, call_id, ESTIMATE_VND,
                                         lambda: provider.complete(step, prompt), TIMEOUT_S)
            try:
                return schema.model_validate_json(comp.text)
            except ValidationError as e:  # output model là dữ liệu không tin cậy
                last_err = e
                one.audit(org, run_id, "model.output_invalid", step=step, n=n)
        raise one.RetryCapReached(f"{step}: {last_err}")

    def plan(state: State, config) -> State:
        p = call_structured(config, "plan", f"Lập kế hoạch nghiên cứu: {state['topic']}", one.ResearchPlan)
        return {"plan": p.model_dump(), "status": "waiting_approval"}

    def approve_plan(state: State, config) -> State:
        # Node này chạy lại từ đầu khi resume -> không đặt hiệu ứng phụ trước interrupt().
        decision = interrupt({"kind": "approve_plan", "plan": state["plan"]})
        org, run_id, _ = _ctx(bound_org, config)
        one.audit(org, run_id, "approval.decided", approved=bool(decision.get("approved")),
                  by=decision.get("by"))
        return {"approval": decision, "status": "approved" if decision.get("approved") else "rejected"}

    def after_approval(state: State) -> str:
        return "report" if state.get("status") == "approved" else END

    def report(state: State, config) -> State:
        org, run_id, _ = _ctx(bound_org, config)
        prompt = "Viết báo cáo cho: " + json.dumps(state["plan"], ensure_ascii=False)
        r = call_structured(config, "report", prompt, one.ResearchReport)
        for action in r.proposed_actions:
            one.record_outbound(org, run_id, action)  # chỉ ghi chờ duyệt, không gửi
        return {"report": r.model_dump(), "status": "done"}

    g = StateGraph(State)
    g.add_node("plan", plan)
    g.add_node("approve_plan", approve_plan)
    g.add_node("report", report)
    g.add_edge(START, "plan")
    g.add_edge("plan", "approve_plan")
    g.add_conditional_edges("approve_plan", after_approval, ["report", END])
    g.add_edge("report", END)
    return g.compile(checkpointer=saver)


def run_config(org: UUID, run_id: str, attempt: int) -> dict[str, Any]:
    return {"configurable": {"thread_id": thread_id_for(org, run_id), "organization_id": str(org),
                             "run_id": run_id, "attempt": attempt}}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--org", required=True)
    ap.add_argument("--run", required=True)
    ap.add_argument("--attempt", type=int, required=True)
    ap.add_argument("--action", choices=["start", "approve", "continue"], required=True)
    a = ap.parse_args()
    org = UUID(a.org)
    provider = FakeProvider(json.loads(os.environ.get("SPIKE_SCRIPT", "{}")))
    with app_connection() as conn:
        graph = build_graph(provider, OrgScopedPostgresSaver(conn, org))
        cfg = run_config(org, a.run, a.attempt)
        if a.action == "start":
            out = graph.invoke({"topic": "thị trường mực in"}, cfg)
        elif a.action == "approve":
            out = graph.invoke(Command(resume={"approved": True, "by": "founder"}), cfg)
        else:
            out = graph.invoke(None, cfg)  # tiếp tục từ checkpoint sau crash
    print(json.dumps({"status": out.get("status"), "interrupt": "__interrupt__" in out}))


if __name__ == "__main__":
    main()

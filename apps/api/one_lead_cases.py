"""Every lead of ONE gets one case until it is won or lost (ONE-090; plan "Quy trình của chính công ty ONE", O1).

Runs only in the ONE organization. The case follows the lead's stage, which people set on the Lead page:

  reply (answer within 24 hours) -> demo (book and run a demo, 3 days) -> proposal (send the price, 2 days)
    -> decide (wait for the answer, 3 days, then call)

A data check reads the lead every hour: the stage moved on -> the case jumps to the matching step; "won" or "lost"
-> the case closes with that outcome; the lead's data erased -> "not_needed". Overdue steps are reminded and
escalated by the case engine. Messages to the lead are still drafted and approved on the Lead page (ONE-057):
nothing here sends anything. A lead gets one case ever.
"""
from datetime import timedelta

import cases
import ledger
import one_leads
import processes
from processes import DONE, CheckResult, Process, Step
from sqlalchemy import text

PROCESS_KEY = "one_lead"
SUBJECT = "one_lead"
OPEN_PER_PASS = 50
OUTCOMES = ("won", "lost", "not_needed")
STEP_OF_STAGE = {"new": "reply", "contacted": "demo", "qualified": "proposal", "proposal": "decide"}
H = timedelta(hours=1)


def follow_stage(conn, row):
    lead = conn.execute(text("SELECT stage, erased_at FROM one_leads WHERE id = CAST(:id AS uuid)"),
                        {"id": row["subject_ref"]}).mappings().first()
    if lead is None or lead["erased_at"] is not None:
        return CheckResult(DONE, "Dữ liệu lead đã xóa.", "not_needed")
    if lead["stage"] == "won":
        return CheckResult(DONE, "Lead đã chốt.", "won")
    if lead["stage"] == "lost":
        return CheckResult(DONE, "Lead không mua.", "lost")
    step = STEP_OF_STAGE[lead["stage"]]
    if step != row["step_key"] and step in LEAD.by_key[row["step_key"]].next:
        return CheckResult(step, f"Lead chuyển sang giai đoạn {lead['stage']}.")
    return None


LEAD = processes.register(Process(
    key=PROCESS_KEY, version=1, title="Theo lead của ONE", outcomes=OUTCOMES,
    steps=(
        Step("reply", "Trả lời lead (soạn thư ở trang Lead, chủ duyệt) hoặc gọi lại", "sales", "person",
             timedelta(hours=24), ("demo", "proposal", "decide"), check=follow_stage, check_every=H),
        Step("demo", "Hẹn và làm demo ONE cho khách", "sales", "person", timedelta(days=3), ("proposal", "decide"),
             check=follow_stage, check_every=H),
        Step("proposal", "Gửi báo giá gói phù hợp", "sales", "person", timedelta(days=2), ("decide",),
             check=follow_stage, check_every=H),
        Step("decide", "Chờ khách trả lời, quá hạn thì gọi chốt", "sales", "person", timedelta(days=3), (DONE,),
             check=follow_stage, check_every=H),
    ),
))


def _owner(conn, org):
    return conn.scalar(text("""SELECT user_id FROM memberships WHERE organization_id=:org AND role='owner'
      AND status='active' AND deleted_at IS NULL ORDER BY created_at, user_id LIMIT 1"""), {"org": org})


def open_new(conn, org, limit=OPEN_PER_PASS):
    """Open a case for each open lead that never had one, on the step of its current stage. Call in the ONE
    organization's transaction (any other organization is left alone). Returns the number opened."""
    if org is None or org != ledger.house_org_id():
        return 0
    rows = conn.execute(text("""SELECT l.id, l.business_name, l.stage, l.source FROM one_leads l
      WHERE l.stage = ANY(:open) AND l.erased_at IS NULL
        AND NOT EXISTS (SELECT 1 FROM cases k WHERE k.process_key = :p AND k.subject_type = :s
          AND k.subject_ref = l.id::text)
      ORDER BY l.received_at, l.id LIMIT :limit"""),
      {"open": list(one_leads.OPEN_STAGES), "p": PROCESS_KEY, "s": SUBJECT, "limit": limit}).mappings().all()
    opened = 0
    for r in rows:
        # The title reaches staff who may not open the Lead page: phone numbers and e-mail addresses are masked.
        name = one_leads.mask(r["business_name"], 80)[0] or "lead"
        who = cases.suggest_assignee(conn, org, "sales") or _owner(conn, org)
        case_id, created = cases.open_case(conn, org, LEAD, title=f"Lead {name}"[:200],
                                           assignee_type="user" if who else None, assignee_id=who,
                                           subject_type=SUBJECT, subject_ref=str(r["id"]))
        if created and r["stage"] != "new":
            # An older lead already further on: start on the step of its stage.
            row = conn.execute(text("SELECT * FROM cases WHERE id=:id FOR UPDATE"), {"id": case_id}).mappings().first()
            cases.advance(conn, org, row, STEP_OF_STAGE[r["stage"]], actor_type="system",
                          note="Lead đã ở giai đoạn sau khi mở Việc.")
        opened += int(created)
    return opened

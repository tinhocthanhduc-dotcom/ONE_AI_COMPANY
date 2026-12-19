"""ONE-181: ONE gives its verdict on the work it handed an app, and puts it in front of the owner (DATA-CONTRACT §116).

The loop (Founder 19/12/2026): ONE hands work to an app (a brief), the app does it and reports back, ONE analyses the
result and hands out the next work. This module closes the "analyses" step for briefs:

- A brief is over when the app says its record ended (or was reviewed) and REPORT_LAG has passed since, so the last
  figures had time to arrive, or when GRACE_DAYS have passed after its due day (Asia/Ho_Chi_Minh).
- The verdict, by code from the results the app tied to the brief (app_briefs._totals), against its goals:
  ratio = the smallest of inquiries / goal_inquiries and orders / goal_orders over the goals that are set;
  met when ratio >= 1, partly when ratio >= PARTLY, missed otherwise; no_goal when the brief set no goal;
  not_taken when the app never accepted a brief it was sent. The verdict and its figures are stored once (final).
- Each verdict opens one "Xem kết quả chiến dịch" case for the owner, so the result is seen and the next work can
  be decided (later passes of the loop read the verdicts to choose what to hand out next).

Internal only: nothing is sent outside, no model is called, figures only (no customer data).
"""
import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import app_briefs
import audit
import cases
import inquiries
import processes
from processes import DONE, Process, Step
from sqlalchemy import text

PROCESS_KEY = "brief_review"
SUBJECT = "app_brief"
GRACE_DAYS = 3  # results of the last days of a brief (late inquiries, orders) still arrive after its due day
REPORT_LAG = timedelta(hours=6)  # the app syncs hourly: give its last figures time to come in after "ended"
PARTLY = 0.5
PER_PASS = 50
VN = ZoneInfo("Asia/Ho_Chi_Minh")
VERDICT_VI = {"met": "Đạt", "partly": "Đạt một phần", "missed": "Không đạt", "no_goal": "Không đặt mục tiêu",
              "not_taken": "App chưa nhận"}

BRIEF_REVIEW = processes.register(Process(
    key=PROCESS_KEY, version=1, title="Xem kết quả chiến dịch", outcomes=("completed", "not_needed"),
    steps=(
        Step("review", "Chủ xem kết quả, quyết việc giao tiếp theo", "owner", "person", timedelta(days=3), (DONE,)),
    ),
))


def verdict(goal_inquiries, goal_orders, totals):
    """(outcome, ratio percent or None) of an accepted brief from its goals and its totals."""
    pairs = [(goal, int(totals.get(key, 0))) for goal, key in ((goal_inquiries, "inquiries"), (goal_orders, "orders"))
             if goal > 0]
    if not pairs:
        return "no_goal", None
    ratio = min(actual / goal for goal, actual in pairs)
    outcome = "met" if ratio >= 1 else "partly" if ratio >= PARTLY else "missed"
    return outcome, int(ratio * 100)


def _today(now):
    return now.astimezone(VN).date()


def _due(conn, now):
    """Briefs that are over and have no verdict yet, oldest due day first."""
    before = _today(now) - timedelta(days=GRACE_DAYS)
    return conn.execute(text("""SELECT id, title, status, goal_inquiries, goal_orders, due_on, app_state, app_state_at
      FROM app_briefs WHERE outcome IS NULL AND status IN ('sent', 'accepted')
        AND (due_on < :before OR (status = 'accepted' AND app_state IN ('ended', 'reviewed') AND app_state_at <= :lag))
      ORDER BY due_on, id LIMIT :n FOR UPDATE SKIP LOCKED"""),
                        {"before": before, "lag": now - REPORT_LAG, "n": PER_PASS}).mappings().all()


def _summary(outcome, figures):
    parts = []
    for key, goal_key, label in (("inquiries", "goal_inquiries", "khách hỏi"), ("orders", "goal_orders", "đơn")):
        goal = figures.get(goal_key, 0)
        got = figures.get(key, 0)
        parts.append(f"{got}/{goal} {label}" if goal else f"{got} {label}")
    if figures.get("revenue_minor"):
        parts.append(f"doanh thu {figures['revenue_minor']:,} đ".replace(",", "."))
    if figures.get("posts"):
        parts.append(f"{figures['posts']} bài")
    return f"{VERDICT_VI[outcome]}: " + ", ".join(parts)


def run(conn, org, now=None):
    """Give a verdict on every brief that is over (at most PER_PASS a pass). Returns the number of verdicts."""
    now = now or conn.scalar(text("SELECT clock_timestamp()"))
    rows = _due(conn, now)
    if not rows:
        return 0
    totals = app_briefs._totals(conn, [r["id"] for r in rows])
    owner = inquiries._owner(conn, org)
    done = 0
    for r in rows:
        got = totals.get(r["id"], {})
        if r["status"] == "sent":
            outcome, ratio = "not_taken", None
        else:
            outcome, ratio = verdict(r["goal_inquiries"], r["goal_orders"], got)
        figures = {"inquiries": int(got.get("inquiries", 0)), "orders": int(got.get("orders", 0)),
                   "revenue_minor": int(got.get("revenue_minor", 0)), "posts": int(got.get("posts", 0)),
                   "goal_inquiries": r["goal_inquiries"], "goal_orders": r["goal_orders"]}
        if ratio is not None:
            figures["ratio_pct"] = ratio
        conn.execute(text("""UPDATE app_briefs SET outcome=:o, outcome_at=:now, outcome_metrics=CAST(:m AS jsonb),
            updated_at=:now, version=version+1 WHERE id=:id"""),
                     {"o": outcome, "now": now, "m": json.dumps(figures, sort_keys=True), "id": r["id"]})
        audit.record(conn, org, "app_brief.verdict", actor_type="system", target_type="app_brief", target_id=r["id"],
                     metadata={"outcome": outcome, "ratio_pct": ratio, "app_state": r["app_state"]})
        title = f"Kết quả chiến dịch: {r['title']} – {VERDICT_VI[outcome]}"[:200]
        cases.open_case(conn, org, BRIEF_REVIEW, title=title, assignee_type="user" if owner else None,
                        assignee_id=owner, subject_type=SUBJECT, subject_ref=str(r["id"]),
                        note=_summary(outcome, figures)[:500], now=now)
        done += 1
    return done


def due_organizations(engine, now=None):
    now = now or datetime.now(VN)
    before = _today(now) - timedelta(days=GRACE_DAYS)
    with engine.connect() as conn:
        return conn.execute(text("SELECT organization_id FROM brief_review_due_organizations(:b)"),
                            {"b": before}).scalars().all()

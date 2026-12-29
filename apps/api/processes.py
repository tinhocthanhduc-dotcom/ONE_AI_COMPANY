"""Processes that cases follow (ADR-0007 D2, docs/company/PROCESSES.md).

A process is code: a list of steps, each with the department that owns it, its autonomy level (A, A+, B, C or
person, ADR-0007 D5), how long it may take (SLA) and which steps may follow. Changing a process is a reviewed
PR; a model never changes one. A case keeps the process version it started with.

A step may carry a data check: a function (conn, case_row) -> CheckResult | None that the case tick calls every
`check_every`. It decides from synced data (money received, a new order) whether the step is finished, so a case
moves on facts, never on what an agent says. Checks only read the tenant's own tables.

The first process (C01) is "manual": work an admin gives a person or agent by hand, done then checked.
Business processes arrive with C05 onwards: "collect" (debt collection, P6) lives in collections.py and is added to
REGISTRY there, so its data checks stay next to the data they read.

A data check may close a case (to DONE) even when the step does not list DONE: data saying "paid" ends the work
whatever step a person is on (ONE-084).
"""
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta

DONE = "done"
LEVELS = ("A", "A+", "B", "C", "person")
DEPARTMENTS = ("owner", "ceo", "strategy", "research", "product", "engineering", "marketing", "sales",
               "customer_care", "operations", "service", "finance", "auditor")
DEPARTMENT_NAMES = {
    "owner": "Chủ", "ceo": "CEO", "strategy": "Chiến lược", "research": "Nghiên cứu", "product": "Sản phẩm",
    "engineering": "Kỹ thuật hệ thống", "marketing": "Marketing", "sales": "Bán hàng",
    "customer_care": "Chăm sóc khách hàng", "operations": "Vận hành – kho", "service": "Dịch vụ kỹ thuật",
    "finance": "Tài chính", "auditor": "Kiểm soát",
}


@dataclass(frozen=True)
class CheckResult:
    to_step: str  # a step listed in `next`, or DONE
    note: str = ""
    outcome_code: str | None = None
    outcome_amount_minor: int | None = None


@dataclass(frozen=True)
class Step:
    key: str
    title: str
    department: str | None  # None: the case keeps its department (set when it was opened)
    level: str
    sla: timedelta | None
    next: tuple[str, ...]
    check: Callable | None = None
    check_every: timedelta = timedelta(hours=1)
    # Who the case goes to when it enters this step: None keeps the assignee; "creator" gives it to the person who
    # opened the case (acceptance); "last_actor" gives it back to the person who last finished this step (rework);
    # "department" to the least loaded staff of the step's department (ONE-084); "owner" to the organization owner.
    assign_to: str | None = None
    # ONE-084: a person may record a customer's promise (date, amount) here; the case moves to this step and waits
    # until the promised day.
    promise_to: str | None = None
    # ONE-085: outcomes a person on this step may close the case with (e.g. "the customer will not buy: price").
    staff_outcomes: tuple[str, ...] = ()
    # ONE-086: with assign_to="last_actor", the step whose last finisher gets the case (default: this step), e.g.
    # the quote goes back to the person who drafted it once the owner approved.
    actor_of: str | None = None
    # ONE-086: the step moves only through its own form (e.g. "quote"), never by a plain "Xong".
    form: str | None = None
    # ONE-098: time between escalation levels once the step is overdue (default cases.ESCALATION_GRACE, 24 hours),
    # e.g. 10 minutes for "answer an inquiry within 5 minutes", or a function (now -> next deadline) that keeps
    # escalation inside working hours (review #220 I2).
    grace: timedelta | Callable | None = None
    # ONE-109: the step is entered only by its own action (e.g. "Chuyển sang báo giá" opens the quote case first),
    # never by a plain "Xong" or an admin's move.
    form_only: bool = False
    # ONE-196 (A2): an overdue step that does not escalate (no reminder, no CEO, never "waiting for the owner"): the
    # work lives elsewhere (a department app closes it), so the overdue mark is all ONE shows.
    escalate: bool = True
    # ONE-226: steps only this step's own data check may move to, never a person or an agent (e.g. past an approval
    # that the business software shows as already carried out).
    check_only: tuple[str, ...] = ()

    def __post_init__(self):
        if self.assign_to not in (None, "creator", "last_actor", "department", "owner"):
            raise ValueError(f"unknown assign_to {self.assign_to}")
        if self.level not in LEVELS:
            raise ValueError(f"unknown level {self.level}")
        if self.department is not None and self.department not in DEPARTMENTS:
            raise ValueError(f"unknown department {self.department}")
        if not self.next:
            raise ValueError("a step needs at least one next step")
        if self.form not in (None, "quote", "inquiry", "prospect", "review_ask", "ad_plan", "app", "restock", "plan"):
            raise ValueError(f"unknown form {self.form}")
        if self.actor_of is not None and self.assign_to != "last_actor":
            raise ValueError("actor_of needs assign_to='last_actor'")


@dataclass(frozen=True)
class Process:
    key: str
    version: int
    title: str
    steps: tuple[Step, ...]
    manual_create: bool = False  # admins may open one by hand from the Việc page
    staff_create: bool = False  # ONE-086: a staff member may open one for themselves ("Việc của tôi")
    outcomes: tuple[str, ...] = ()  # outcome codes a person may record when closing
    # ONE-110 (review #239 L1): a person may record money collected with "Xong" only here (manual work). Sales and
    # debt collection get their money from synced data, never from a click (ONE-111, review #240 L1).
    staff_amount: bool = False
    by_key: dict = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        mapping = {s.key: s for s in self.steps}
        if len(mapping) != len(self.steps) or DONE in mapping:
            raise ValueError("step keys must be unique and not 'done'")
        for s in self.steps:
            for n in s.next:
                if n != DONE and n not in mapping:
                    raise ValueError(f"{self.key}.{s.key} -> unknown step {n}")
            if s.staff_outcomes and (DONE not in s.next or not set(s.staff_outcomes) <= set(self.outcomes)):
                raise ValueError(f"{self.key}.{s.key} staff outcomes must be process outcomes on a closing step")
            if s.actor_of is not None and s.actor_of not in mapping:
                raise ValueError(f"{self.key}.{s.key} takes the actor of unknown step {s.actor_of}")
            if not set(s.check_only) <= set(mapping) or (s.check_only and s.check is None):
                raise ValueError(f"{self.key}.{s.key} check_only needs a check and known steps")
            if s.promise_to is not None and s.promise_to not in mapping:
                raise ValueError(f"{self.key}.{s.key} promises to unknown step {s.promise_to}")
        object.__setattr__(self, "by_key", mapping)

    @property
    def first(self):
        return self.steps[0]

    def step(self, key):
        return self.by_key.get(key)


MANUAL = Process(
    key="manual", version=1, title="Việc giao tay", manual_create=True, staff_amount=True,
    outcomes=("completed", "not_needed", "failed"),
    steps=(
        Step("do", "Người phụ trách làm", None, "person", timedelta(hours=24), ("check",), assign_to="last_actor"),
        Step("check", "Người giao nghiệm thu", None, "person", timedelta(hours=24), ("do", DONE), assign_to="creator"),
    ),
)

REGISTRY = {p.key: p for p in (MANUAL,)}


def register(process):
    if process.key in REGISTRY:
        raise ValueError(f"process {process.key} already registered")
    REGISTRY[process.key] = process
    return process


def get(key):
    return REGISTRY.get(key)


def quiet_steps():
    """'process.step' keys of steps that never escalate (ONE-196); the case tick leaves them out."""
    return sorted(f"{p.key}.{st.key}" for p in REGISTRY.values() for st in p.steps if not st.escalate)

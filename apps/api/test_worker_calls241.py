"""ONE-241: every call the worker loop makes fits the function it calls.

The loop catches each pass's errors so one broken pass never stops the others; a call with a missing argument then only
shows as a failing step on "Sức khỏe hệ thống" once it runs for real (review_asks.expire_followups, 30/12/2026).
"""
import ast
import inspect
import textwrap

import pytest
import review_asks
import worker
from main import engine
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction
from test_auth import context  # noqa: F401  (fixture)
from test_biz_metrics import mctx  # noqa: F401  (fixture)
from test_zns_followups164 import asks, open_followups, ready, zctx  # noqa: F401  (fixture)


def misfits(source, names):
    """(calls checked, those whose arguments do not fit) for the `module.function(...)` calls in `source`."""
    checked, wrong = 0, []
    for call in ast.walk(ast.parse(textwrap.dedent(source))):
        if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                and isinstance(call.func.value, ast.Name) and inspect.ismodule(names.get(call.func.value.id))):
            continue
        function = getattr(names[call.func.value.id], call.func.attr)
        if not inspect.isfunction(function) or any(isinstance(a, ast.Starred) for a in call.args) \
                or any(k.arg is None for k in call.keywords):
            continue
        checked += 1
        try:
            inspect.signature(function).bind(*call.args, **{k.arg: k.value for k in call.keywords})
        except TypeError as error:
            wrong.append(f"{ast.unparse(call)}: {error}")
    return checked, wrong


def test_nc_241_01_every_call_of_the_worker_loop_fits_its_function():
    checked, wrong = misfits(inspect.getsource(worker.main), vars(worker))
    assert wrong == [] and checked >= 40


def test_nc_241_02_the_check_sees_a_missing_argument():
    assert misfits("review_asks.expire_followups()", vars(worker))[1]


@pytest.mark.parametrize(("handed", "days", "result"), [(False, 6, "not_needed"), (False, 4, "pending"),
                                                       (True, 8, "not_needed"), (True, 6, "pending")])
def test_nc_241_03_the_worker_closes_followups_nobody_sent(zctx, handed, days, result):  # noqa: F811
    _ids, app = ready(zctx)
    open_followups(zctx)
    with zctx["admin"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("""UPDATE review_asks SET created_at = now() - make_interval(days => :d),
            handed_at = CASE WHEN :h THEN now() - make_interval(days => :d) END,
            handed_app_id = CASE WHEN :h THEN CAST(:app AS uuid) END WHERE organization_id = :a"""),
                  {"d": days, "h": handed, "app": app["id"], "a": zctx["a"]})
    with tenant_transaction(engine(), TenantContext(zctx["a"])) as c:
        review_asks.expire_followups(c, zctx["a"])  # as worker.main calls it
    assert {a["result"] for a in asks(zctx).values()} == {result}

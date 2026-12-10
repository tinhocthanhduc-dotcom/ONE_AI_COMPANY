"""ONE-094: recurring ink plans (P5) removed by the owner's decision of 10/12/2026.

The API, the web page and the worker pass are gone; the "ink" process stays registered so cases opened before the
removal still show their steps and close by themselves; the recurring_plans table and its data are kept."""
import inspect

import main
import processes
import recurring_p5
import repurchase_p1
import worker


def test_nc_094_01_no_plan_api():
    paths = {getattr(r, "path", "") for r in main.app.router.routes}
    assert not any(p.startswith("/org/recurring-plans") for p in paths)
    assert not hasattr(main, "recurring_api")


def test_nc_094_02_worker_does_not_infer_or_open_ink_cases():
    src = inspect.getsource(worker)
    assert src.count("recurring_p5") == 1  # only the import that registers the process
    assert "RECURRING_ENABLED" not in src
    for name in ("infer", "open_due", "run", "update_plan", "due_organizations"):
        assert not hasattr(recurring_p5, name), name


def test_nc_094_03_old_ink_cases_still_close():
    ink = processes.get("ink")
    assert ink is not None and ink is recurring_p5.INK
    assert [s.key for s in ink.steps] == ["confirm", "deliver", "wait_order", "owner"]
    assert all(s.check is not None for s in ink.steps)


def test_nc_094_04_repurchase_no_longer_skips_plan_customers():
    assert "recurring_plans" not in inspect.getsource(repurchase_p1)


def test_nc_094_05_image_no_longer_copies_the_removed_module():
    from pathlib import Path
    dockerfile = (Path(__file__).parent / "Dockerfile").read_text()
    assert "recurring_api.py" not in dockerfile and "recurring_p5.py" in dockerfile

"""Shared test setup.

ONE-155: the control group (effect.py) keeps ~10% of eligible old customers without a case. Tests written before it
seed random customers and expect every eligible one to get a case, so the default share is 0 in tests; the effect
tests set it themselves.
"""
import pytest


@pytest.fixture(autouse=True)
def _no_control_group(monkeypatch):
    import effect
    monkeypatch.setattr(effect, "DEFAULT_PCT", 0)

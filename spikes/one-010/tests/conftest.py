import json
import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest

SPIKE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SPIKE_DIR))

import one_controls as one
from lg_checkpoint_rls import setup_checkpoint_schema


@pytest.fixture(scope="session", autouse=True)
def schema():
    one.ensure_schema()
    setup_checkpoint_schema()


@pytest.fixture
def org():
    o = uuid4()
    one.open_account(o, 1_000_000)
    return o


@pytest.fixture
def run_id():
    return f"run-{uuid4().hex[:8]}"


def run_cli(module, *args, script=None, crash=None):
    env = {**os.environ, "SPIKE_SCRIPT": json.dumps(script or {})}
    env.pop("SPIKE_CRASH_AFTER_RESERVE", None)
    if crash:
        env["SPIKE_CRASH_AFTER_RESERVE"] = crash
    return subprocess.run([sys.executable, str(SPIKE_DIR / f"{module}.py"), *args],
                          cwd=SPIKE_DIR, env=env, capture_output=True, text=True, timeout=60, check=False)

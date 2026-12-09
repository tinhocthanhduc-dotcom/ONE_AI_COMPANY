"""ONE-070: sync.py run as a script must share one module with the connectors' `from sync import ...`."""
import os
import subprocess
import sys
from pathlib import Path

PROBE = """
import runpy, sys
try:
    runpy.run_path("sync.py", run_name="__main__")
except SystemExit as exc:
    assert exc.code == 2, exc.code  # no SYNC_DATABASE_URL: main() stops before its loop
script = sys.modules["sync"]  # what the script registered (absent without the fix: a fresh import below)
from sync import SourceData
print("same" if script.SourceData is SourceData and script.main.__globals__ is vars(script) else "different")
"""


def test_nc_070_01_script_and_connectors_share_the_module():
    env = {k: v for k, v in os.environ.items() if k not in ("SYNC_DATABASE_URL",)}
    here = Path(__file__).parent
    out = subprocess.run([sys.executable, "-c", PROBE], cwd=here, env=env, capture_output=True, text=True, timeout=60, check=False)
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.strip().endswith("same")

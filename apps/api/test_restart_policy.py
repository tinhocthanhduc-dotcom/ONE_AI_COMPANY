"""After a server reboot Docker must bring ONE back by itself."""
import pathlib
import re

COMPOSE = pathlib.Path(__file__).resolve().parents[2] / "compose.yaml"


def test_long_running_services_come_back_after_a_reboot():
    text = COMPOSE.read_text(encoding="utf-8").split("\nservices:\n", 1)[-1].split("\nvolumes:\n", 1)[0]
    parts = re.split(r"^  ([a-z_]+):\n", text, flags=re.MULTILINE)[1:]
    policy = {name: re.findall(r"^    restart: (.+)$", body, flags=re.MULTILINE)
              for name, body in zip(parts[::2], parts[1::2], strict=True)}
    assert {"db", "api", "worker", "web"} <= policy.keys()
    # migrate runs once and exits: a restart policy would run it again and again.
    assert policy.pop("migrate") == []
    # Not "always": a service stopped on purpose (auto_update.sh before its backup) must stay stopped after a reboot.
    assert all(p == ["unless-stopped"] for p in policy.values()), policy

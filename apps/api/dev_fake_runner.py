"""Synthetic dev runner for ONE-008 dry runs. Reads a ticket file, prints a JSON plan, changes nothing."""
import json
import os
import sys


def main(path):
    with open(path, encoding="utf-8") as handle:
        ticket = json.load(handle)
    plan = {
        "dry_run": True,
        "repo": ticket["repo"],
        "issue_number": ticket["issue_number"],
        "steps": ["read ticket", "propose change", "stop before push"],
        "diff": "",
        # Lets tests prove the runner sees no dispatcher secrets (NC-008-04).
        "env_keys": sorted(os.environ),
    }
    print(json.dumps(plan))


if __name__ == "__main__":
    main(sys.argv[1])

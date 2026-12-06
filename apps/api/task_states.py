"""Task lifecycle shared by API and migration."""
TRANSITIONS_003 = {
    "draft": ("ready", "cancelled"),
    "ready": ("running", "cancelled"),
    "running": ("review", "done", "failed", "blocked", "ready"),
    "review": ("changes", "done"),
    "changes": ("ready", "cancelled"),
    "blocked": ("ready", "cancelled"),
    "failed": ("ready", "cancelled"),
    "done": (),
    "cancelled": (),
}

# Migration 003 uses this frozen contract. Future changes must define a new version.
TRANSITIONS = TRANSITIONS_003

"""Task lifecycle for the API."""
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

# Migration 003 contains its own frozen snapshot.
TRANSITIONS = TRANSITIONS_003

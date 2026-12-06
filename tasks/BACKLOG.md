# Sprint 0–2 backlog (proposed)
| ID | Task | Writer | Reviewer | Dependency | Acceptance |
|---|---|---|---|---|---|
| ONE-000 | Repo skeleton & CI | Codex | Claude | — | see ticket |
| ONE-001 | Threat model + data contract | Claude | Codex | 000 | ADR, trust boundaries, data map, negative cases |
| ONE-002 | DB schema, migrations, org isolation | Codex | Claude | 001 | two tenants, no cross-read/write, rollback test |
| ONE-003 | Auth & RBAC | Codex | Claude | 002 | deny-by-default, roles, negative tests |
| ONE-004 | Task API/state machine | Codex | Claude | 003 | valid transitions, claim race tests, idempotency |
| ONE-005 | Audit & approvals | Claude | Codex | 004 | append-only app permissions, stale approval invalid |
| ONE-006 | Budget ledger | Codex | Claude | 005 | atomic reservation and reconciliation, stop on unknown usage |
| ONE-007 | Worker & recovery | Codex | Claude | 006 | timeout, retry cap, lease, no duplicate effects |
| ONE-008 | Dev dispatcher dry run | Codex | Claude | 007 | approved issue only, isolated runner, cancel, no merge |
| ONE-009 | Independent integration/security tests | Claude | Codex | 008 | attack/negative cases and evidence |

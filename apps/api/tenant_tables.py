"""Every table of the public schema in one of five groups (ONE-168, ADR-0008 D9).

The platform admin's backup, reset and purge (ADR-0008 PR 4–6) go by these groups, so no table is forgotten:
- platform: ONE's own administration and migration state; never part of one organization.
- identity: organizations, memberships and the person tables without organization_id (users, user_credentials,
  sessions), handled per person on purge (ADR-0008 D5): people who belong only to the purged organization go with it.
- config: how the organization is set up (agents, policies, budgets, sources, connections, switches). Kept on reset.
- business: data the organization produced or synced. Deleted on reset.
- history: append-only or money records kept on reset (audit, model spend that budgets count against).

test_platform168 fails when a migration adds a table that is not listed here, so a new table must be placed on purpose.
"""

PLATFORM = frozenset({"alembic_version", "platform_admins", "platform_sessions", "platform_audit_events", "platform_notices"})
IDENTITY = frozenset({"organizations", "memberships", "users", "user_credentials", "sessions"})
# Tables without organization_id, other than PLATFORM: removed per person on purge, never by organization_id.
PERSON_TABLES = frozenset({"users", "user_credentials", "sessions"})
CONFIG = frozenset({
    "agent_departments", "agent_schedules", "agents", "autonomy_rules", "budget_accounts", "business_profiles",
    "business_units", "channel_connections", "connected_apps", "data_sources", "effect_settings", "ledger_plans", "message_wordings",
    "one_form_versions", "plan_limits", "policy_versions", "process_switches", "review_settings", "send_switches", "staff_profiles", "support_templates",
})
HISTORY = frozenset({"audit_events", "usage_ledger", "budget_reservations"})
BUSINESS = frozenset({
    "action_plans", "ad_plans", "ad_spend", "agent_reports", "agent_work", "app_briefs", "app_inquiries", "app_notes", "app_outbox", "app_results", "app_reviews", "app_schedules",
    "auto_plans", "content_item_stats",
    "app_task_decisions", "app_tasks", "approvals", "autonomy_sends", "bank_transactions", "biz_contracts", "biz_conversations",
    "biz_customers", "biz_equipment", "biz_ink_calls", "biz_inventory", "biz_order_fees", "biz_order_lines", "biz_order_recipients",
    "biz_orders", "biz_payables", "biz_pl_months", "biz_purchase_lines", "biz_purchase_orders",
    "biz_post_metrics", "biz_products", "biz_quotes", "biz_receipts", "biz_receivables", "biz_reviews",
    "biz_search_terms", "biz_service_jobs", "biz_service_lines", "biz_service_tickets", "bulk_email_recipients", "case_drafts", "case_events", "case_quotes",
    "cases", "collection_subjects", "contact_consents", "content_plan_items", "contract_items", "contracts",
    "daily_briefs", "dev_tickets", "effect_assignments", "goals", "inquiries", "kpi_targets", "ledger_capital",
    "ledger_customers", "ledger_einvoice_refs", "ledger_expenses", "ledger_invoices", "ledger_new_customer_months",
    "ledger_payments", "ledger_subscriptions", "messenger_intake_status", "messenger_seen", "new_customer_reviews",
    "one_leads", "outbound_actions", "outbox_reactions", "owner_requests", "request_items", "restock_lists", "prospects", "recurring_plans", "review_asks", "review_replies", "sent_messages",
    "service_health",
    "source_comparisons", "source_files", "staff_targets", "stock_items", "stock_moves", "support_tickets", "sync_runs", "task_runs", "tasks",
    "web_form_status",
})

# ONE-177 (ADR-0008 D9): business tables a reset keeps, because kept tables point to them without ON DELETE
# (usage_ledger -> task_runs, autonomy_rules -> tasks / approvals, agent_schedules -> tasks): the agents' work trail.
RESET_KEEP = frozenset({"tasks", "task_runs", "approvals"})
RESET = BUSINESS - RESET_KEEP

GROUPS = {"platform": PLATFORM, "identity": IDENTITY, "config": CONFIG, "business": BUSINESS, "history": HISTORY}


def group_of(table):
    for name, tables in GROUPS.items():
        if table in tables:
            return name
    return None

"""Pages of the menu this organization has nothing on yet (ONE-230, DATA-CONTRACT §154).

The web folds them away under "Chưa dùng"; every page stays reachable and no permission depends on this. A page is
listed only while the tables behind it are empty for the organization, so it comes back by itself with the first row.
"""
from sqlalchemy import text

# Page -> tables that put something on it. Setup pages (/sources, /apps, /staff…) are never here.
PAGES = {
    "/quotes": ("biz_quotes", "inquiries"),
    "/contracts": ("contracts", "biz_contracts"),
    "/restock": ("biz_inventory",),
    "/repairs": ("biz_service_tickets", "biz_service_jobs", "biz_equipment"),
    "/support": ("support_tickets",),
    "/messages": ("connected_apps",),
    "/app-work": ("connected_apps",),
    "/channel-board": ("connected_apps", "channel_connections", "biz_post_metrics", "biz_reviews"),
    "/prospects": ("prospects",),
    "/ads": ("ad_plans",),
    "/content-plan": ("content_plan_items",),
    "/channels": ("channel_connections",),
    "/consents": ("contact_consents",),
    "/schedules": ("agent_schedules",),
}
_SQL = "SELECT " + ", ".join(
    " OR ".join(f"EXISTS(SELECT 1 FROM {t})" for t in tables) + f" AS p{i}" for i, tables in enumerate(PAGES.values()))


def unused(conn):
    row = conn.execute(text(_SQL)).one()
    return [page for page, used in zip(PAGES, row, strict=True) if not used]

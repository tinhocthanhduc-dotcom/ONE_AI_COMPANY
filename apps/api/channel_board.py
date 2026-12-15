"""ONE-162: one month of marketing per channel (DATA-CONTRACT §111).

Founder 15/12/2026 20:27 VN ("làm"): for each channel, what was posted, how many saw it, how many asked and how many
became new customers with what first-order revenue, in one table instead of scattered over ONE and the apps.

Sources of each figure (nothing new is stored; ONE calls no model and no outside service):
- posts and views: the connected apps' monthly results (§93 `app_results`, summed over every app with
  `app_briefs.month_totals`). The marketing app reports posts per channel as `posts_<channel>`, Zalo OA posts as
  `oa_posts`, and (from its ONE-162 change) short videos per platform as `video_<platform>` / `views_<platform>`.
  A figure is `None` (no data) when no app reported the month, or, for views, when no app reported views for one of
  the channel's own platforms: a zero would read as "nobody watched".
- inquiries: `inquiries` received in the month (Vietnam dates), by source (§78).
- new customers and first-order revenue: inquiries counted as a new customer whose first order falls in the month
  (§79, the same figures as /org/inquiries/new-customers), by source.
- "Chưa rõ nguồn": new customers of the sales software in the month with no inquiry behind them, so the owner sees
  how much is still unattributed.

Admin+ only (first-order revenue is sales data).
"""
from dataclasses import dataclass

import app_briefs
import inquiries
from sqlalchemy import text


@dataclass(frozen=True)
class Channel:
    key: str
    label: str
    sources: tuple[str, ...]
    posts: tuple[str, ...] = ()
    views: tuple[str, ...] = ()
    content: bool = True  # a channel ONE or an app posts content to (else a direct way customers reach the shop)


# Video platform codes of the marketing app (SHORT_VIDEO_CHANNELS) in lower case: tiktok, reels, fb, ig, shorts, zalo.
CHANNELS = (
    Channel("zalo_oa", "Zalo OA", ("zalo_oa",), ("oa_posts",), ("views_zalo",)),
    Channel("facebook", "Facebook", ("facebook",), ("posts_facebook", "video_reels", "video_fb", "video_ig"),
            ("views_reels", "views_fb", "views_ig")),
    Channel("google_maps", "Google Maps", ("google_maps",), ("posts_google",)),
    Channel("website", "Website (Google tìm kiếm)", ("website",), ("posts_web",)),
    Channel("google_ads", "Quảng cáo Google", ("google_ads",)),
    Channel("youtube", "YouTube", ("youtube",), ("video_shorts",), ("views_shorts",)),
    Channel("tiktok", "TikTok", ("tiktok",), ("video_tiktok",), ("views_tiktok",)),
    Channel("zalo", "Zalo cá nhân", ("zalo",), content=False),
    Channel("phone_call", "Gọi điện", ("phone_call",), content=False),
    Channel("walk_in", "Đến cửa hàng", ("walk_in",), content=False),
    Channel("referral", "Người quen giới thiệu", ("referral",), content=False),
    Channel("outreach", "Tìm khách quanh đây", ("field_visit", "new_business"), content=False),
    Channel("other", "Khác", ("other",), content=False),
)
# Zalo OA posts before the app reported `oa_posts`: its article and video posts.
OA_FALLBACK = ("posts_zalo", "video_zalo")


def _sum(reported, keys):
    return sum(reported.get(k, 0) for k in keys)


def _posts(channel, reported):
    if reported is None or not channel.posts:
        return None
    if channel.key == "zalo_oa" and "oa_posts" not in reported:
        return _sum(reported, OA_FALLBACK)
    return _sum(reported, channel.posts)


def _views(channel, reported):
    # Review #342 M1: only the channel's own platforms count; another platform's views say nothing about this one.
    # The app sends `views_<platform>` only once it has read a figure for it (review DICH-VU-SEO #210 M1).
    if reported is None or not any(k in reported for k in channel.views):
        return None
    return _sum(reported, channel.views)


def build(conn, month_start, month_end):
    """The board for [month_start, month_end) (first days of two consecutive months)."""
    received = dict(conn.execute(text("""SELECT source, count(*) FROM inquiries
      WHERE (received_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::date >= :start
        AND (received_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::date < :end
      GROUP BY source"""), {"start": month_start, "end": month_end}).all())
    new = inquiries.new_customers(conn, month_start, month_end)
    by_source = {s["source"]: s for s in new["by_source"]}
    reported = app_briefs.month_totals(conn, month_start)
    rows = []
    for ch in CHANNELS:
        rows.append({
            "key": ch.key, "label": ch.label, "content": ch.content, "sources": list(ch.sources),
            "posts": _posts(ch, reported), "views": _views(ch, reported),
            "inquiries": sum(int(received.get(s, 0)) for s in ch.sources),
            "new_customers": sum(by_source.get(s, {}).get("customers", 0) for s in ch.sources),
            "first_orders_minor": sum(by_source.get(s, {}).get("first_orders_minor", 0) for s in ch.sources),
        })
    reported_any = reported is not None
    totals = {
        "posts": reported.get("posts", 0) if reported_any else None,
        "views": reported.get("video_views", 0) if reported_any else None,
        "inquiries": sum(r["inquiries"] for r in rows),
        "new_customers": new["via_inquiries"],
        "first_orders_minor": new["via_inquiries_minor"],
    }
    unknown = max(0, new["all_new_customers"] - new["via_inquiries"])
    return {
        "channels": rows, "totals": totals,
        "oa_followers": reported.get("oa_followers") if reported_any else None,
        "apps_reported": reported_any,
        "all_new_customers": new["all_new_customers"], "unattributed_new_customers": unknown,
        "returning_via_inquiries": new["returning_via_inquiries"],
    }

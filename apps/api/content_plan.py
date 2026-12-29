"""Monthly content calendar and its results (ONE-050, ADR-0006 D5). Level A: internal only.

- POST /org/content-plan (admin+): code builds one month's plan, N website posts and M Facebook
  posts a week, spread over the remaining days, with Search Console opportunity keywords and
  best-selling products as topics. No model, nothing leaves the system.
- POST /org/content-plan/items/{id} (admin+): change the day, topic or keyword, or skip an item.
- GET /org/content-plan?month=YYYY-MM (admin+, like metrics: revenue, best sellers, search terms): items with results computed here: approval and
  delivery state of the post prepared from the item, Search Console clicks/impressions of the post's
  page (WordPress, by slug) 7 and 30 days after it went out, Facebook engagement of the post (PR2, from
  the facebook_page read source) and orders carrying the item's code.

ONE-156 (DATA-CONTRACT §106): the plan may also hold short videos (`video_per_week`). A video item has a product, key
message, call to action and platforms, and a script brief (Markdown, computed here) the owner pastes into the video
script skill. The video is made outside ONE and posted by the marketing app: the app reads the month's videos with a
key that has `content.read` (for_app), says which of its records took each one (accept), and reports `posts_video`
and `video_views` for that record through /ext/v1/results; the item shows those figures.

ONE-190 (DATA-CONTRACT §122, L4 M1): a connected app with `content.read` may also take website and Facebook items
(for_app with channel wordpress / facebook_page); ONE prepares no post of its own for an item an app took, and an item
with a live ONE post cannot be taken. The app that took an item reports when and where it posted it (mark_posted):
the item shows "posted" with the link.

ONE-159 (DATA-CONTRACT §108): Zalo OA posts (`oa_per_week`) work the same way. An OA item has the video texts but no
platforms, and the owner marks up to MAX_BROADCASTS of a month's OA items as broadcasts (`oa_broadcasts` when the plan
is made, `broadcast` on an item). The marketing app reads them with channel=zalo_oa, posts and broadcasts what the
owner approves in the app, and reports `oa_posts` and `oa_broadcasts` for the record that took the item.

ONE-214 (DATA-CONTRACT §141): Google Business posts (`google_per_week`) work like Zalo OA posts, without broadcasts.
ONE-215 (§142): set_pace changes the posts a week of any channel for the rest of a month that may already have a plan.
ONE-236 (§159): videos of one product are kept VIDEO_GAP_DAYS apart and each takes another angle (pick_video);
refresh_videos does the same for a month already planned.

"Orders with the code" is a sure match. Search clicks are the post's own page. Nothing here says a
post caused a sale; the web page states that.
"""
import calendar
import re
import unicodedata
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import audit
import biz_metrics
import campaign
import model_input
import support
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction

router = APIRouter(prefix="/org/content-plan")
CHANNELS = ("wordpress", "facebook_page", "video", "zalo_oa", "google_business")
APP_CHANNELS = ("video", "zalo_oa", "google_business")  # made and posted by a connected app, which reads and takes them
# ONE-190 (L4 M1): an app may take an item of any channel; a website or Facebook item it took gets no post from ONE.
PLATFORMS = ("tiktok", "reels", "shorts", "facebook")
DEFAULT_PLATFORMS = ["tiktok", "reels", "shorts"]
ACTION_TYPES = {"wordpress": "outbound.wordpress", "facebook_page": "outbound.facebook_page"}
MONTH = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
MAX_MONTHS_AHEAD = 2
MAX_WEB_PER_WEEK = 7
MAX_FB_PER_WEEK = 14
MAX_VIDEO_PER_WEEK = 7
MAX_OA_PER_WEEK = 7
MAX_GOOGLE_PER_WEEK = 7
# ONE-215: posts a week the owner sets per channel (set_pace), with their cadence key and limit.
PACE_KEYS = {"wordpress": "web_per_week", "facebook_page": "facebook_per_week", "video": "video_per_week",
             "zalo_oa": "oa_per_week", "google_business": "google_per_week"}
MAX_PER_WEEK = {"web_per_week": MAX_WEB_PER_WEEK, "facebook_per_week": MAX_FB_PER_WEEK,
                "video_per_week": MAX_VIDEO_PER_WEEK, "oa_per_week": MAX_OA_PER_WEEK,
                "google_per_week": MAX_GOOGLE_PER_WEEK}
# ONE-214: short posts planned up to one a day; their topics go on from one month to the next (recent_counts).
DAILY_CHANNELS = {"zalo_oa": "oa_per_week", "google_business": "google_per_week"}
# Broadcasts a month the plan may mark. Zalo's own monthly quota per follower is checked by the app that sends.
MAX_BROADCASTS = 4
PRODUCT_CHARS = 200
MESSAGE_CHARS = 500
CTA_CHARS = 200
DEFAULT_CTA = "Nhắn tin cho cửa hàng để được tư vấn và báo giá"
TOPIC_CHARS = 300
KEYWORD_CHARS = 200
PRODUCT_DAYS = 90
TOPIC_SOURCES = 10
# ONE-236: products a plan draws topics from, and how many best sellers are read to find that many different ones
# (one product sold in several sizes or under several names counts once, see topic_name).
PRODUCT_TOPICS = 20
PRODUCTS_READ = 60
REFRESH_ROUNDS = 10
VIDEO_GAP_DAYS = 14  # days between two videos about the same product, when there are enough products
MEASURE_DAYS = (7, 30)
COLUMNS = ("id, month, planned_on, channel, topic, keyword, campaign, status, product, key_message, cta, platforms, "
           "app_id, app_ref, accepted_at, broadcast, posted_at, post_url, action_plan_id, skip_reason, created_at, updated_at")
# ONE-239 (ADR-0010): an item of a plan the owner refused, or let expire, is void: no page, plan or app counts it.
ALIVE = """NOT EXISTS (SELECT 1 FROM action_plans p WHERE p.id = action_plan_id AND p.status IN ('rejected', 'expired'))"""
# ONE-240: why the app dropped an item: its own posts fill the day or week, its cap of ONE items, its user.
SKIP_REASONS = ("app_taken", "over_cap", "app_user")
POST_URL = re.compile(r"^https://[^\s<>\"]{1,492}$")
SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_CONTROLS = re.compile(r"[\x00-\x1f\x7f-\x9f  ]")
# Channels people reach by searching Google: topics start from search terms, the others from best sellers.
SEARCH_CHANNELS = ("wordpress", "google_business")
RECENT_MONTHS = 3
GENERIC = {"wordpress": "Bài giới thiệu cửa hàng và dịch vụ", "facebook_page": "Tin ngắn về cửa hàng và dịch vụ",
           "video": "Video giới thiệu cửa hàng và dịch vụ", "zalo_oa": "Bài Zalo OA giới thiệu cửa hàng và dịch vụ",
           "google_business": "Bài Google giới thiệu cửa hàng và dịch vụ"}


def access(role):
    # Same marker main.access sets; the security middleware enforces it before the route runs.
    def mark(fn):
        fn.required_role = role
        return fn
    return mark


def _engine():
    from main import engine  # imported late: main adds these routes
    return engine()


def _tx(org):
    return tenant_transaction(_engine(), TenantContext(org))


def parse_month(value):
    """First day of a "YYYY-MM" month, or ValueError."""
    match = MONTH.fullmatch(value or "") if isinstance(value, str) else None
    if match is None:
        raise ValueError("month must be YYYY-MM")
    return date(int(match.group(1)), int(match.group(2)), 1)


def add_months(first, n):
    month = first.month - 1 + n
    return date(first.year + month // 12, month % 12 + 1, 1)


def video_text(value, limit):
    """Owner text of a video or Zalo OA item, which the marketing app reads: phone numbers and e-mail addresses
    masked."""
    masked, _ = support.mask(value if isinstance(value, str) else "")
    return clean_label(masked, limit)


def clean_label(value, limit):
    """One line of plain text: no controls, single spaces, cut to `limit`. Empty when nothing is left."""
    if not isinstance(value, str):
        return ""
    return " ".join(_CONTROLS.sub(" ", value).split())[:limit].strip()


def spread(days, count):
    """`count` days picked evenly from `days` (a list in order); repeats a day when count > len(days)."""
    if not days or count <= 0:
        return []
    return [days[min(len(days) - 1, (2 * k + 1) * len(days) // (2 * count))] for k in range(count)]


def month_weeks(first, today):
    """Days of the month after `today`, one list per calendar week (Monday first)."""
    last = date(first.year, first.month, calendar.monthrange(first.year, first.month)[1])
    start = max(first, today + timedelta(days=1))
    weeks = {}
    day = start
    while day <= last:
        weeks.setdefault(day.isocalendar()[:2], []).append(day)
        day += timedelta(days=1)
    return list(weeks.values())


def week_share(days, per_week):
    """Items `days` of one week get. A partial week gets its share, rounded half up, so a 3-day tail of a 7-per-week
    plan still has 3."""
    return per_week if len(days) == 7 else (per_week * len(days) * 2 + 7) // 14


def plan_days(first, today, per_week):
    """Days of the month after `today`, `per_week` per calendar week, spread inside each week."""
    return [day for days in month_weeks(first, today) for day in spread(days, week_share(days, per_week))]


def topic_sources(engine, org):
    """(keywords, products) as cleaned labels, from figures computed by code. Search queries and product
    names are strangers' text: cleaned (model_input) and cut, used as data only."""
    with biz_metrics.snapshot_transaction(engine, TenantContext(org)) as conn:
        found = biz_metrics.search_opportunities(conn)
        tz = biz_metrics._timezone(conn)
        today = datetime.now(ZoneInfo(tz)).date()
        params = {"start": today - timedelta(days=PRODUCT_DAYS - 1), "stop": today + timedelta(days=1), "tz": tz,
                  "cancelled": list(biz_metrics.CANCELLED)}
        items, _more = biz_metrics._top_products(conn, params, PRODUCTS_READ)
    queries = []
    if found:
        queries = [i["query"] for i in found["opportunities"]] + [i["query"] for i in found["top_queries"]]
    names = [i["label"] for i in items if i["key"] != "unmatched" and i["label"]]
    labels = {f"k{i}": str(q)[:KEYWORD_CHARS] for i, q in enumerate(queries)}
    labels |= {f"p{i}": str(n)[:200] for i, n in enumerate(names)}
    clean, _dropped, _hits = model_input.build_model_input(labels)
    keywords, products = [], []
    for i in range(len(queries)):
        k = clean_label(clean.get(f"k{i}"), KEYWORD_CHARS)
        if k and model_input.REDACTED not in k and k.lower() not in {x.lower() for x in keywords}:
            keywords.append(k)
    for i in range(len(names)):
        p = clean_label(clean.get(f"p{i}"), 200)
        if p and model_input.REDACTED not in p and not any(same_topic(topic_name(p), topic_name(x)) for x in products):
            products.append(p)
    return keywords[:TOPIC_SOURCES], products[:PRODUCT_TOPICS], today


# Sizes and counts: "140g", "1 kg", "500 tờ"; units that also end model names ("107w") or stand after one ("2385 chai")
# count only when written together with the number, or not at all.
_MEASURE = re.compile(r"\b\d+(?:[.,]\d+)*(?:\s?(?:mg|g|gr|gram|gsm|kg|ml|lit|lít|mm|cm|gb|tb|tờ|trang)|(?:l|cái|chai|hộp|bộ|cuộn))\b")
_PAPER = re.compile(r"a[3-6]")
_LONG_MODEL = re.compile(r"[^\W\d_]*(\d{4,})[^\W\d_]*")  # "tn2385", "6030w", "l2321dn": the number is the model
_MODEL = re.compile(r"[^\W\d_]+(\d{3}[^\W\d_]*)")  # "lbp611cn"


def _model(word):
    """The model code of a word with a digit, or None: "TN2385", "TN-2385" and "2385" are one model, "107w" and "135w"
    two."""
    if _PAPER.fullmatch(word) or len(word) < (3 if word.isdigit() else 2) or not any(ch.isdigit() for ch in word):
        return None
    match = _LONG_MODEL.fullmatch(word) or _MODEL.fullmatch(word)
    return match.group(1) if match else word


def topic_name(label):
    """What a product name or search term is about: (first word, model codes, all words), sizes and paper formats left
    out. "Mực nạp chai 12A 140g" and "Mực nạp 12A/ 303" share the first word and a code; "Trống drum 12A" does not."""
    words = re.findall(r"[^\W_]+", _MEASURE.sub(" ", unicodedata.normalize("NFC", label or "").lower()))
    codes = frozenset(code for code in map(_model, words) if code)
    return (words[0] if words else "", codes, tuple(words))


def same_topic(a, b):
    """Two topic_name values about the same thing: same kind of product (first word) for a shared model code, or the
    same words when a name has no code."""
    return a[2] == b[2] or (a[0] == b[0] and bool(a[1] & b[1]))


def topic_pool(channel, keywords, products):
    """(kind, label) topics of a channel in the order it uses them; a generic one when there is nothing to go by."""
    ordered = ([("kw", k) for k in keywords] + [("p", p) for p in products]) if channel in SEARCH_CHANNELS \
        else ([("p", p) for p in products] + [("kw", k) for k in keywords])
    return ordered or [("g", GENERIC[channel])]


def build_items(first, today, web_per_week, fb_per_week, keywords, products, video_per_week=0, oa_per_week=0,
                oa_broadcasts=0, google_per_week=0, used=None, videos=()):
    """The plan as dicts (planned_on, channel, topic, keyword, and for videos and Zalo OA posts product, key_message,
    cta; platforms for videos; broadcast for OA posts). Website posts lead with keywords (search traffic), the others
    with products; each falls back to the other list, then a generic topic. The texts are a starting point the owner
    edits. `oa_broadcasts` OA posts, spread over the month, are marked as broadcasts. `used` {channel: items of recent
    months} (recent_counts) makes Zalo OA and Google posts go on where they stopped, so a daily channel does not start
    over with the same topics each month (Google treats repeated posts as spam). `videos` (video_uses): the videos
    planned around this month, which pick_video keeps away from."""
    items, videos = [], list(videos)
    for channel, per_week in (("wordpress", web_per_week), ("facebook_page", fb_per_week), ("video", video_per_week),
                              ("zalo_oa", oa_per_week), ("google_business", google_per_week)):
        pool = topic_pool(channel, keywords, products)
        if channel == "video":
            items += [pick_video(pool, day, videos) for day in plan_days(first, today, per_week)]
            continue
        start = (used or {}).get(channel, 0) if channel in DAILY_CHANNELS else 0
        items += [plan_item(channel, pool, n, day) for n, day in enumerate(plan_days(first, today, per_week), start)]
    oa = [i for i in items if i["channel"] == "zalo_oa"]
    for n in range(min(oa_broadcasts, MAX_BROADCASTS, len(oa))):
        # Spread over the month: the first of each slice of the OA posts.
        oa[n * len(oa) // min(oa_broadcasts, MAX_BROADCASTS, len(oa))]["broadcast"] = True
    items.sort(key=lambda i: (i["planned_on"], i["channel"]))
    return items


def plan_item(channel, pool, n, day):
    """The item a channel gets for `day` with the n-th topic of its pool (topic_pool), going round. Videos: pick_video."""
    kind, label = pool[n % len(pool)]
    item = {"planned_on": day, "channel": channel, "keyword": label if kind == "kw" else None}
    if channel in DAILY_CHANNELS:
        item |= _post_texts(channel, kind, label, n // len(pool))
    elif kind == "kw":
        item["topic"] = f"Bài về từ khóa: {label}"
    elif kind == "p":
        item["topic"] = f"Giới thiệu sản phẩm: {label}"
    else:
        item["topic"] = label
    item["topic"] = item["topic"][:TOPIC_CHARS]
    return item


# Angles a Zalo OA / Google post takes on the same product or search term, one more each time the topics come round.
PRODUCT_ANGLES = (
    ("giới thiệu: {}", "{}: dùng cho ai, lợi ích chính, vì sao nên mua ở cửa hàng"),
    ("cách chọn đúng: {}", "Cách nhận biết và chọn đúng {} cho máy đang dùng, tránh mua nhầm"),
    ("mẹo dùng bền: {}", "Mẹo dùng và bảo quản {} để bền, bản in đẹp"),
    ("hỏi đáp: {}", "Trả lời 2-3 câu khách hay hỏi trước khi mua {}"),
)
KEYWORD_ANGLES = (
    ("trả lời khách tìm: {}", "Giải đáp ngắn câu khách hay tìm \"{}\" và cách cửa hàng giúp"),
    ("kinh nghiệm: {}", "Kinh nghiệm thực tế về \"{}\": nên xem gì trước, tránh gì"),
    ("lỗi hay gặp: {}", "Lỗi hay gặp liên quan \"{}\" và cách xử lý"),
    ("khi nào nên gọi thợ: {}", "Với \"{}\": việc nào tự làm được, khi nào nên gọi cửa hàng"),
)
POST_PREFIX = {"zalo_oa": "Bài OA", "google_business": "Bài Google"}


def _post_texts(channel, kind, label, turn=0):
    """Topic, product, key message and call to action of a planned Zalo OA or Google Business post (no figures, no
    prices). `turn`: how many times the topics have come round; each turn takes the next angle."""
    product = None
    if kind == "g":
        topic, message = label, "Cửa hàng làm gì, cho ai, vì sao nên chọn"
    else:
        angles = PRODUCT_ANGLES if kind == "p" else KEYWORD_ANGLES
        title, text_ = angles[turn % len(angles)]
        topic, message = f"{POST_PREFIX[channel]} {title.format(label)}", text_.format(label)
        product = label[:PRODUCT_CHARS] if kind == "p" else None
    return {"topic": topic, "product": product, "key_message": message[:MESSAGE_CHARS], "cta": DEFAULT_CTA,
            "broadcast": False}


# Angles a video takes on the same product or search term (ONE-236): each video about it takes one not used in the last
# months, so two videos about one product are two different scripts.
VIDEO_ANGLES = {
    "p": (
        ("Video giới thiệu: {}", "{}: dùng cho ai, lợi ích chính, vì sao nên mua ở cửa hàng"),
        ("Video cách chọn đúng: {}", "Cách nhận biết và chọn đúng {}: quay cận cảnh điểm cần xem, tránh mua nhầm"),
        ("Video hướng dẫn dùng: {}", "Làm mẫu từng bước dùng {}, quay cận tay thao tác, chỉ chỗ hay làm sai"),
        ("Video lỗi hay gặp: {}", "Một lỗi khách hay gặp với {}: dấu hiệu, nguyên nhân, cách xử lý"),
        ("Video hỏi đáp: {}", "Trả lời một câu khách hay hỏi trước khi mua {}"),
        ("Video hậu trường: {}", "Cửa hàng kiểm tra {} thế nào trước khi giao cho khách"),
    ),
    "kw": (
        ("Video trả lời khách tìm: {}", "Trả lời ngắn, dễ hiểu câu khách hay tìm \"{}\" và cách cửa hàng giúp"),
        ("Video kinh nghiệm: {}", "Kinh nghiệm thực tế về \"{}\": nên xem gì trước, tránh gì"),
        ("Video tự làm hay gọi thợ: {}", "Với \"{}\": việc nào tự làm được, khi nào nên gọi cửa hàng"),
    ),
    "g": (("{}", "Cửa hàng làm gì, cho ai, vì sao nên chọn"),),
}
TOPUP_PREFIX = "Giao bù: "  # month_plan.topup_items puts it before the topic


def _video_texts(kind, label, angle=0):
    """Topic, product, key message, call to action and platforms of a planned video (no figures, no prices)."""
    title, message = VIDEO_ANGLES[kind][angle]
    return {"topic": title.format(label), "product": label[:PRODUCT_CHARS] if kind == "p" else None,
            "key_message": message.format(label)[:MESSAGE_CHARS], "cta": DEFAULT_CTA,
            "platforms": list(DEFAULT_PLATFORMS)}


def video_use(day, topic, label):
    """One planned video as pick_video compares it."""
    return {"day": day, "topic": (topic or "").removeprefix(TOPUP_PREFIX), "name": topic_name(label or topic)}


def video_uses(c, first, without=()):
    """Videos planned (not skipped) from RECENT_MONTHS before `first`'s month on, those with an id in `without` left
    out."""
    return [video_use(r.planned_on, r.topic, r.label) for r in c.execute(text("""SELECT planned_on, topic,
        coalesce(product, keyword, topic) AS label FROM content_plan_items
      WHERE channel='video' AND status IN ('planned', 'proposed') AND month >= :since AND id <> ALL(CAST(:without AS uuid[]))
      ORDER BY planned_on, id"""), {"since": add_months(first, -RECENT_MONTHS), "without": [str(i) for i in without]})]


def _video_gap(day, name, uses):
    """Days between `day` and the nearest video about `name`; None when there is none."""
    return min((abs((day - u["day"]).days) for u in uses if same_topic(u["name"], name)), default=None)


def pick_video(pool, day, uses, *, in_order=False):
    """The video for `day`: the topic of `pool` with no video less than VIDEO_GAP_DAYS away, the least used first, then
    pool order (`in_order`: pool order alone); with too few topics, the one whose nearest video is furthest. It takes
    the first angle not used on that topic yet, or the one used longest ago. The pick is added to `uses`."""
    def rank(n):
        name = topic_name(pool[n][1])
        gap = _video_gap(day, name, uses)
        if gap is None or gap >= VIDEO_GAP_DAYS:
            return (0, 0 if in_order else sum(same_topic(u["name"], name) for u in uses), n)
        return (1, -gap, n)

    kind, label = pool[min(range(len(pool)), key=rank)]
    name = topic_name(label)
    last = {}
    for n, (title, _message) in enumerate(VIDEO_ANGLES[kind]):
        last[n] = max((u["day"] for u in uses if same_topic(u["name"], name)
                       and u["topic"].startswith(title.format("").strip())), default=date.min)
    item = {"planned_on": day, "channel": "video", "keyword": label if kind == "kw" else None}
    item |= _video_texts(kind, label, min(last, key=lambda n: (last[n], n)))
    item["topic"] = item["topic"][:TOPIC_CHARS]
    uses.append(video_use(day, item["topic"], label))
    return item


def script_brief(item):
    """Markdown the owner pastes into the video script skill: what the video is about, nothing about customers."""
    names = {"tiktok": "TikTok", "reels": "Facebook/Instagram Reels", "shorts": "YouTube Shorts", "facebook": "Facebook"}
    lines = [f"# Bản giao kịch bản video {item['campaign']}", "",
             f"- Ngày đăng dự kiến: {item['planned_on']}",
             f"- Chủ đề: {item['topic']}"]
    if item.get("product"):
        lines.append(f"- Sản phẩm/dịch vụ: {item['product']}")
    if item.get("keyword"):
        lines.append(f"- Từ khóa khách tìm: {item['keyword']}")
    if item.get("key_message"):
        lines.append(f"- Ý chính cần nói: {item['key_message']}")
    if item.get("cta"):
        lines.append(f"- Câu kêu gọi cuối video: {item['cta']}")
    lines += [f"- Kênh đăng: {', '.join(names.get(p, p) for p in item.get('platforms') or [])}",
              "- Khuôn hình: dọc 9:16, dài 30–60 giây, 3 giây đầu nói ngay vấn đề của khách",
              f"- Mã nội dung: {item['campaign']} (khách đọc mã này khi đặt hàng để đo đơn từ video)",
              "", "Không ghi giá nếu chủ chưa đưa giá; không dùng tên, số điện thoại của khách."]
    return "\n".join(lines)


class PlanCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    month: str = Field(min_length=7, max_length=7)
    web_per_week: int = Field(ge=0, le=MAX_WEB_PER_WEEK)
    facebook_per_week: int = Field(ge=0, le=MAX_FB_PER_WEEK)
    video_per_week: int = Field(default=0, ge=0, le=MAX_VIDEO_PER_WEEK)
    oa_per_week: int = Field(default=0, ge=0, le=MAX_OA_PER_WEEK)
    oa_broadcasts: int = Field(default=0, ge=0, le=MAX_BROADCASTS)
    google_per_week: int = Field(default=0, ge=0, le=MAX_GOOGLE_PER_WEEK)


class PlanPace(BaseModel):
    model_config = ConfigDict(extra="forbid")
    month: str = Field(min_length=7, max_length=7)
    web_per_week: int | None = Field(default=None, ge=0, le=MAX_WEB_PER_WEEK)
    facebook_per_week: int | None = Field(default=None, ge=0, le=MAX_FB_PER_WEEK)
    video_per_week: int | None = Field(default=None, ge=0, le=MAX_VIDEO_PER_WEEK)
    oa_per_week: int | None = Field(default=None, ge=0, le=MAX_OA_PER_WEEK)
    google_per_week: int | None = Field(default=None, ge=0, le=MAX_GOOGLE_PER_WEEK)


class VideoRefresh(BaseModel):
    model_config = ConfigDict(extra="forbid")
    month: str = Field(min_length=7, max_length=7)


class ItemChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    planned_on: date | None = None
    topic: str | None = Field(default=None, max_length=TOPIC_CHARS)
    keyword: str | None = Field(default=None, max_length=KEYWORD_CHARS)
    status: Literal["planned", "skipped"] | None = None
    # Videos only (ONE-156). An empty product or call to action clears it; the key message is required.
    product: str | None = Field(default=None, max_length=PRODUCT_CHARS)
    key_message: str | None = Field(default=None, max_length=MESSAGE_CHARS)
    cta: str | None = Field(default=None, max_length=CTA_CHARS)
    platforms: list[Literal["tiktok", "reels", "shorts", "facebook"]] | None = Field(default=None, min_length=1,
                                                                                       max_length=4)
    # Zalo OA posts only (ONE-159): send this post as one of the month's broadcasts.
    broadcast: bool | None = None


@router.post("", status_code=201)
@access("admin")
def create_plan(data: PlanCreate, request: Request):
    s = request.state.session
    org = s["organization_id"]
    try:
        first = parse_month(data.month)
    except ValueError:
        raise HTTPException(422, "Invalid month") from None
    if data.oa_broadcasts > 0 and data.oa_per_week == 0:
        raise HTTPException(422, "Broadcasts need Zalo OA posts")
    if data.web_per_week + data.facebook_per_week + data.video_per_week + data.oa_per_week + data.google_per_week == 0:
        raise HTTPException(422, "Nothing to plan")
    keywords, products, today = topic_sources(_engine(), org)
    this_month = today.replace(day=1)
    if not this_month <= first <= add_months(this_month, MAX_MONTHS_AHEAD):
        raise HTTPException(422, "Month out of range")
    with _tx(org) as c:
        used, videos = recent_counts(c, first), video_uses(c, first)
    items = build_items(first, today, data.web_per_week, data.facebook_per_week, keywords, products,
                        data.video_per_week, data.oa_per_week, data.oa_broadcasts, data.google_per_week, used, videos)
    if not items:
        raise HTTPException(422, "No days left in this month")
    cadence = {k: getattr(data, k) for k in CADENCE}
    with _tx(org) as c:
        if not insert_plan(c, org, first, items, cadence, len(keywords), len(products), user_id=s["user_id"],
                           request=request):
            raise HTTPException(409, "Plan exists")
        return {"month": data.month, "items": _items(c, first)}


@router.post("/pace", status_code=201)
@access("admin")
def set_pace(data: PlanPace, request: Request):
    """ONE-215: posts a week of each channel sent, from tomorrow to the month's end, in a month with or without a plan.
    Raising adds items on days without one (a day whose item was skipped counts as empty); lowering skips the surplus,
    spread over the week: first those no app took, then those an app took (it drops the post it has not sent; if the post
    went out first, mark_posted takes the item back). Kept, even above the number asked: items posted, with a live ONE
    post, marked as a broadcast or edited by a person, and videos an app took (someone is making them). `kept_over` says
    how many items that leaves above the pace. The pace goes to the audit event, so the following months are planned the same way (month_plan.last_cadence)."""
    s = request.state.session
    org = s["organization_id"]
    try:
        first = parse_month(data.month)
    except ValueError:
        raise HTTPException(422, "Invalid month") from None
    pace = {key: getattr(data, key) for key in PACE_KEYS.values() if getattr(data, key) is not None}
    if not pace:
        raise HTTPException(422, "Nothing to change")
    keywords, products, today = topic_sources(_engine(), org)
    this_month = today.replace(day=1)
    if not this_month <= first <= add_months(this_month, MAX_MONTHS_AHEAD):
        raise HTTPException(422, "Month out of range")
    weeks = month_weeks(first, today)
    with _tx(org) as c:
        c.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": f"content-plan:{org}"})
        used = recent_counts(c, first)
        items, skip, over = [], [], 0
        for channel, key in PACE_KEYS.items():
            if key not in pace:
                continue
            rows = c.execute(text("""SELECT id, planned_on, app_id IS NOT NULL AS taken,
                broadcast OR posted_at IS NOT NULL OR (channel = 'video' AND app_id IS NOT NULL)
                OR EXISTS (SELECT 1 FROM audit_events e WHERE e.action = 'content_plan.change'
                  AND e.actor_type = 'user' AND e.target_id = content_plan_items.id
                  AND e.metadata->'fields' <> '["status"]'::jsonb) AS fixed
              FROM content_plan_items WHERE month=:m AND channel=:ch AND status IN ('planned', 'proposed')
                AND planned_on > :today
              ORDER BY planned_on, id FOR UPDATE"""), {"m": first, "ch": channel, "today": today}).mappings().all()
            live = has_live_posts(c, [r["id"] for r in rows]) if channel in ACTION_TYPES else set()
            active = [{**r, "fixed": r["fixed"] or r["id"] in live} for r in rows]
            days = []
            for week in weeks:
                want, held = week_share(week, pace[key]), [r for r in active if r["planned_on"] in week]
                add, drop = pace_week(week, want, held)
                days += add
                skip += drop
                over += max(0, len(held) - len(drop) - want)
            pool = topic_pool(channel, keywords, products)
            if channel == "video":
                videos = video_uses(c, first, skip)
                items += [pick_video(pool, day, videos) for day in sorted(days)]
            else:
                items += [plan_item(channel, pool, n, day) for n, day in enumerate(days, used.get(channel, 0))]
        if skip:
            c.execute(text("""UPDATE content_plan_items SET status='skipped', broadcast=false, skipped_by_app=false,
              skip_reason=NULL, updated_at=now() WHERE id = ANY(:ids)"""), {"ids": skip})
        ids = add_items(c, org, first, items, user_id=s["user_id"], source="pace")
        audit.record(c, org, "content_plan.pace", actor_id=s["user_id"], target_type="content_plan", target_id=None,
                     request=request, metadata={"month": data.month, "added": len(ids), "skipped": len(skip), "kept_over": over, **pace})
        return {"month": data.month, "added": len(ids), "skipped": len(skip), "kept_over": over,
                "items": _items(c, first), "pace": current_pace(c, first, today)}


@router.post("/videos/refresh", status_code=201)
@access("admin")
def refresh_videos(data: VideoRefresh, request: Request):
    """ONE-236: replace the videos of a planned month, from tomorrow on, that are too close to another one about the same
    product or repeat its angle. A replaced item is skipped and a new one takes its day, so an app that took it drops it
    and takes the new one (the app copies an item once, it would not see a changed topic). Kept: videos posted or edited
    by a person, and those no topic would improve; asking again changes nothing more."""
    s = request.state.session
    org = s["organization_id"]
    try:
        first = parse_month(data.month)
    except ValueError:
        raise HTTPException(422, "Invalid month") from None
    keywords, products, today = topic_sources(_engine(), org)
    this_month = today.replace(day=1)
    if not this_month <= first <= add_months(this_month, MAX_MONTHS_AHEAD):
        raise HTTPException(422, "Month out of range")
    pool = topic_pool("video", keywords, products)
    with _tx(org) as c:
        c.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": f"content-plan:{org}"})
        rows = c.execute(text("""SELECT id, planned_on, topic, coalesce(product, keyword, topic) AS label
          FROM content_plan_items i WHERE month=:m AND channel='video' AND status='planned' AND planned_on > :today
            AND posted_at IS NULL
            AND NOT EXISTS (SELECT 1 FROM audit_events e WHERE e.action = 'content_plan.change'
              AND e.actor_type = 'user' AND e.target_id = i.id AND e.metadata->'fields' <> '["status"]'::jsonb)
          ORDER BY planned_on, id FOR UPDATE OF i"""), {"m": first, "today": today}).mappings().all()
        uses = video_uses(c, first, [r["id"] for r in rows])
        # Without products (source down, no recent order) nothing is better than what is planned.
        planned = [(r["id"], video_use(r["planned_on"], r["topic"], r["label"])) for r in rows]
        skip, items = replacements(pool, planned, uses) if products else ([], [])
        if skip:
            c.execute(text("""UPDATE content_plan_items SET status='skipped', skipped_by_app=false, skip_reason=NULL,
              updated_at=now()
              WHERE id = ANY(:ids)"""), {"ids": skip})
        add_items(c, org, first, items, user_id=s["user_id"], source="video_refresh")
        audit.record(c, org, "content_plan.video_refresh", actor_id=s["user_id"], target_type="content_plan",
                     target_id=None, request=request, metadata={"month": data.month, "replaced": len(skip)})
        return {"month": data.month, "replaced": len(skip), "items": _items(c, first)}


def replacements(pool, planned, fixed):
    """(ids to skip, items to put in their place) for the `planned` videos [(id, video_use)] by day, next to the
    `fixed` ones (video_use). First the videos that are fine as they are stay, so a crowded one never takes their
    product; then each other one is replaced when that is better: further from the next video about its product, or a
    topic text not used yet where it repeats one. Gone over again until nothing changes, so asking twice changes
    nothing more."""
    now, items = dict(planned), {}
    for _round in range(REFRESH_ROUNDS):
        fine, crowded = list(fixed), []
        for item_id, use in now.items():
            gap = _video_gap(use["day"], use["name"], fine)
            if (gap is None or gap >= VIDEO_GAP_DAYS) and use["topic"] not in {u["topic"] for u in fine}:
                fine.append(use)
            else:
                crowded.append(item_id)
        changed = False
        for item_id in crowded:
            use, others = now[item_id], [*fixed, *(u for i, u in now.items() if i != item_id)]
            gap, texts = _video_gap(use["day"], use["name"], others), {u["topic"] for u in others}
            trial = list(others)
            item = pick_video(pool, use["day"], trial)
            new_gap = _video_gap(use["day"], trial[-1]["name"], others)
            nearer = new_gap is not None and new_gap < min(VIDEO_GAP_DAYS, VIDEO_GAP_DAYS if gap is None else gap)
            further = gap is not None and gap < VIDEO_GAP_DAYS and (new_gap is None or new_gap > gap)
            if further or (use["topic"] in texts and item["topic"] not in texts and not nearer):
                now[item_id], items[item_id], changed = trial[-1], item, True
        if not changed:
            break
    return list(items), list(items.values())


def pace_week(days, want, active):
    """(days to add an item on, ids to skip) so that one week's `days` hold `want` items of a channel. `active`: its
    planned items there ({id, planned_on, fixed, taken}); fixed ones are never skipped, those an app took only once the
    others are gone."""
    surplus = len(active) - want
    if surplus > 0:
        drop = []
        for taken in (False, True):
            group = [r["id"] for r in active if not r["fixed"] and r["taken"] == taken]
            kept = spread(group, max(0, len(group) - (surplus - len(drop))))
            drop += [i for i in group if i not in kept]
        return [], drop
    taken = {r["planned_on"] for r in active}
    free = [d for d in days if d not in taken]
    missing = want - len(active)
    return spread(free, min(missing, len(free))) + spread(days, missing - len(free)), []


def current_pace(c, first, today):
    """{per-week key: posts a week} the rest of the month now holds. The recorded cadence when the days left fit it,
    otherwise the highest pace fully reached (a daily channel with one day skipped shows 6, so 7 can be chosen again)."""
    import month_plan  # imported late: month_plan imports this module
    recorded = month_plan.last_cadence(c) or {}
    counts = {r.channel: r.n for r in c.execute(text("""SELECT channel, count(*) AS n FROM content_plan_items
      WHERE month=:m AND status IN ('planned', 'proposed') AND planned_on > :today GROUP BY channel"""),
                                                    {"m": first, "today": today})}
    out = {}
    for channel, key in PACE_KEYS.items():
        totals = [len(plan_days(first, today, n)) for n in range(MAX_PER_WEEK[key] + 1)]
        have, known = counts.get(channel, 0), recorded.get(key, 0)
        if known < len(totals) and totals[known] == have:
            out[key] = known
        else:
            out[key] = totals.index(max(t for t in totals if t <= have))
    return out


def recent_counts(c, first):
    """{channel: items} in `first`'s month and the RECENT_MONTHS before it: where a new item
    goes on in the list of topics and angles."""
    return {r.channel: r.n for r in c.execute(text(f"""SELECT channel, count(*) AS n FROM content_plan_items
      WHERE channel = ANY(:ch) AND month BETWEEN :since AND :m AND {ALIVE} GROUP BY channel"""),
                                              {"ch": list(PACE_KEYS), "since": add_months(first, -RECENT_MONTHS),
                                               "m": first})}


CADENCE = ("web_per_week", "facebook_per_week", "video_per_week", "oa_per_week", "oa_broadcasts",
           "google_per_week")


def insert_plan(c, org, first, items, cadence, keywords, products, *, user_id, request=None, auto=False, beside=(),
                plan_id=None):
    """Insert a month's items unless that month has a plan already (False); items of the `beside` channels are no plan. `cadence` (CADENCE keys) goes to the audit
    event, where ONE-183 reads it back to plan the next month the same way; `auto` marks a plan the worker made.
    `plan_id` (ONE-239): the items are proposed with this action plan and no app sees them before the owner approves."""
    c.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": f"content-plan:{org}"})
    if c.scalar(text(f"SELECT EXISTS(SELECT 1 FROM content_plan_items WHERE month=:m AND channel <> ALL(:beside) AND {ALIVE})"),
                {"m": first, "beside": list(beside)}):
        return False
    for item in items:
        c.execute(text("""INSERT INTO content_plan_items(id,organization_id,month,planned_on,channel,topic,keyword,
          campaign,product,key_message,cta,platforms,broadcast,created_by,action_plan_id,status)
          VALUES (:id,:org,:m,:d,:ch,:t,:k,:code,:product,:message,:cta,:platforms,:broadcast,:by,:plan,:status)"""),
          {"id": uuid4(), "org": org, "m": first, "d": item["planned_on"], "ch": item["channel"],
           "t": item["topic"], "k": item["keyword"], "code": campaign.new_code(), "by": user_id,
           "product": item.get("product"), "message": item.get("key_message"), "cta": item.get("cta"),
           "platforms": item.get("platforms"), "broadcast": item.get("broadcast", False), **_gate(plan_id)})
    audit.record(c, org, "content_plan.create", actor_type="system" if auto else "user",
                 actor_id=None if auto else user_id, target_type="content_plan", target_id=None, request=request,
                 metadata={"month": first.isoformat()[:7], "items": len(items), **cadence, "keywords": keywords,
                           "products": products, **({"auto": True} if auto else {})})
    return True


def _gate(plan_id):
    return {"plan": plan_id, "status": "planned" if plan_id is None else "proposed"}


def add_items(c, org, first, items, *, user_id, source, plan_id=None):
    """ONE-193: add items to a month that may already have a plan (ONE's top-up when a KPI is behind). Same columns as
    insert_plan; the apps take them like any item, once approved when they come with a `plan_id` (ONE-239). Audit
    `content_plan.add {month, items, source}` (system)."""
    c.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": f"content-plan:{org}"})
    ids = []
    for item in items:
        item_id = uuid4()
        c.execute(text("""INSERT INTO content_plan_items(id,organization_id,month,planned_on,channel,topic,keyword,
          campaign,product,key_message,cta,platforms,broadcast,created_by,action_plan_id,status)
          VALUES (:id,:org,:m,:d,:ch,:t,:k,:code,:product,:message,:cta,:platforms,false,:by,:plan,:status)"""),
          {"id": item_id, "org": org, "m": first, "d": item["planned_on"], "ch": item["channel"],
           "t": item["topic"][:TOPIC_CHARS], "k": item.get("keyword"), "code": campaign.new_code(), "by": user_id,
           "product": item.get("product"), "message": item.get("key_message"), "cta": item.get("cta"),
           "platforms": item.get("platforms"), **_gate(plan_id)})
        ids.append(str(item_id))
    if ids:
        audit.record(c, org, "content_plan.add", actor_type="system", target_type="content_plan", target_id=None,
                     metadata={"month": first.isoformat()[:7], "items": len(ids), "source": source})
    return ids


@router.post("/items/{item_id}")
@access("admin")
def change_item(item_id: UUID, data: ItemChange, request: Request):
    s = request.state.session
    org = s["organization_id"]
    with _tx(org) as c:
        if data.broadcast:
            # Review #336 L1: marking broadcasts is serialized per organization BEFORE any row is locked, so two
            # owners marking two posts at once wait for each other instead of deadlocking; the second sees the first.
            c.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                      {"key": f"content-plan-broadcast:{org}"})
        row = c.execute(text(f"SELECT {COLUMNS}, skipped_by_app FROM content_plan_items WHERE id=:id FOR UPDATE"),
                        {"id": item_id}).mappings().first()
        if row is None:
            raise HTTPException(404, "Not found")
        values = {k: row[k] for k in ("planned_on", "topic", "keyword", "status", "product", "key_message", "cta",
                                      "platforms", "broadcast", "skipped_by_app", "skip_reason")}
        by_app = row["channel"] in APP_CHANNELS
        app_fields = [data.product, data.key_message, data.cta]
        if not by_app and any(v is not None for v in app_fields):
            raise HTTPException(422, "Video fields on a post")
        if row["channel"] != "video" and data.platforms is not None:
            raise HTTPException(422, "Platforms on a post")
        if row["channel"] != "zalo_oa" and data.broadcast is not None:
            raise HTTPException(422, "Broadcast on a post")
        if data.planned_on is not None:
            if data.planned_on.replace(day=1) != row["month"]:
                raise HTTPException(422, "Day must stay in the plan's month")
            values["planned_on"] = data.planned_on
        if data.topic is not None:
            # Review #330 L1: the marketing app reads a video's topic and keyword too, so they are masked like the rest.
            values["topic"] = (video_text if by_app else clean_label)(data.topic, TOPIC_CHARS)
            if not values["topic"]:
                raise HTTPException(422, "Topic is required")
        if data.keyword is not None:
            values["keyword"] = (video_text if by_app else clean_label)(data.keyword, KEYWORD_CHARS) or None
        if data.status is not None:
            values["status"] = data.status
            if data.status == "planned" and row["action_plan_id"] is not None:
                # ONE-239: restoring a line never goes round the owner's approval of the plan it belongs to.
                plan = c.scalar(text("SELECT status FROM action_plans WHERE id=:id"), {"id": row["action_plan_id"]})
                if plan in ("rejected", "expired"):
                    raise HTTPException(409, "Plan not approved")
                if plan == "pending":
                    values["status"] = "proposed"
                elif row["status"] == "skipped" and not row["skipped_by_app"] and s["role"] != "owner":
                    raise HTTPException(403, "Owner only")  # it would hand over a line the owner did not approve
        if data.product is not None:
            values["product"] = video_text(data.product, PRODUCT_CHARS) or None
        if data.key_message is not None:
            values["key_message"] = video_text(data.key_message, MESSAGE_CHARS)
            if not values["key_message"]:
                raise HTTPException(422, "Key message is required")
        if data.cta is not None:
            values["cta"] = video_text(data.cta, CTA_CHARS) or None
        if data.platforms is not None:
            values["platforms"] = [p for p in PLATFORMS if p in data.platforms]
        if data.broadcast is not None:
            values["broadcast"] = data.broadcast
        if values["status"] == "skipped" and data.broadcast:
            raise HTTPException(422, "Skipped item cannot be a broadcast")
        settle_status(values, by_app=row["skipped_by_app"] if data.status is None else False,
                      reason=row["skip_reason"])
        if values["broadcast"] and not row["broadcast"]:
            # Under the lock above, every earlier marking has committed, so this count is the one that decides.
            marked = c.scalar(text("""SELECT count(*) FROM content_plan_items
              WHERE month=:m AND channel='zalo_oa' AND broadcast AND status <> 'skipped' AND id <> :id"""),
                              {"m": row["month"], "id": item_id})
            if marked >= MAX_BROADCASTS:
                raise HTTPException(409, "Broadcast limit")
        c.execute(text("""UPDATE content_plan_items SET planned_on=:planned_on, topic=:topic, keyword=:keyword,
          status=:status, product=:product, key_message=:key_message, cta=:cta, platforms=:platforms,
          broadcast=:broadcast, skipped_by_app=:skipped_by_app, skip_reason=:skip_reason, updated_at=now()
          WHERE id=:id"""),
                  values | {"id": item_id})
        audit.record(c, org, "content_plan.change", actor_id=s["user_id"], target_type="content_plan_item",
                     target_id=item_id, request=request,
                     metadata={"fields": sorted(k for k, v in data.model_dump().items() if v is not None)})
        return next(i for i in _items(c, row["month"]) if i["id"] == str(item_id))


@router.get("")
@access("admin")
def get_plan(request: Request, month: str = Query(min_length=7, max_length=7)):
    org = request.state.session["organization_id"]
    try:
        first = parse_month(month)
    except ValueError:
        raise HTTPException(422, "Invalid month") from None
    with _tx(org) as c:
        today = datetime.now(ZoneInfo(biz_metrics._timezone(c))).date()
        return {"month": month, "items": _items(c, first), "pace": current_pace(c, first, today)}


def _items(c, first):
    """Items of one month with results computed from outbound actions, Search Console rows and orders."""
    rows = c.execute(text(f"SELECT {COLUMNS} FROM content_plan_items WHERE month=:m AND {ALIVE} ORDER BY planned_on, channel, id"),
                     {"m": first}).mappings().all()
    if not rows:
        return []
    ids = [str(r["id"]) for r in rows]
    # Latest approval prepared from each item (its id is in the payload's source), with its action.
    posts = {r["item"]: r for r in c.execute(text("""SELECT DISTINCT ON (a.action_payload->'source'->>'plan_item_id')
        a.action_payload->'source'->>'plan_item_id' AS item, a.id AS approval_id, a.status AS approval_status,
        a.action_payload->>'slug' AS slug, a.action_payload->>'publish_at' AS publish_at, a.expires_at < now() AS expired,
        o.status AS delivery, o.updated_at AS delivered_at, o.provider_message_id AS post_id
      FROM approvals a LEFT JOIN outbound_actions o ON o.organization_id = a.organization_id AND o.approval_id = a.id
      WHERE a.action_type IN ('outbound.wordpress', 'outbound.facebook_page') AND a.action_payload->>'op' = 'publish'
        AND a.action_payload->'source'->>'plan_item_id' = ANY(:ids)
      ORDER BY a.action_payload->'source'->>'plan_item_id', a.created_at DESC"""), {"ids": ids}).mappings()}
    codes = [r["campaign"] for r in rows]
    orders = {r["code"]: r for r in c.execute(text("""SELECT o.extra->>'campaign' AS code, count(*) AS orders,
        coalesce(sum(o.total_minor), 0) AS revenue_minor
      FROM biz_orders o WHERE o.extra->>'campaign' = ANY(:codes)
        AND o.source_id IN (SELECT ds.id FROM data_sources ds WHERE ds.deleted_at IS NULL)
        AND NOT (o.status IS NOT NULL AND lower(normalize(btrim(o.status), NFC)) = ANY(:cancelled))
      GROUP BY 1"""), {"codes": codes, "cancelled": list(biz_metrics.CANCELLED)}).mappings()}
    # ONE-050 PR2: engagement of the Facebook posts that went out, by the post id Facebook returned.
    post_ids = [p["post_id"] for p in posts.values() if p["post_id"] and p["delivery"] == "sent"]
    engagement = {r["external_id"]: r for r in c.execute(text("""SELECT DISTINCT ON (m.external_id) m.external_id,
        m.reactions, m.comments, m.shares, m.views, m.clicks, m.synced_at
      FROM biz_post_metrics m WHERE m.external_id = ANY(:ids)
        AND m.source_id IN (SELECT ds.id FROM data_sources ds WHERE ds.deleted_at IS NULL)
      ORDER BY m.external_id, m.synced_at DESC"""), {"ids": post_ids}).mappings()} if post_ids else {}
    videos = _video_results(c, [r for r in rows if r["channel"] == "video" and r["app_id"] is not None])
    oa = _oa_results(c, [r for r in rows if r["channel"] == "zalo_oa" and r["app_id"] is not None])
    # ONE-191: the app's last daily totals for each item it took.
    stats = {r["item_id"]: {"day": r["day"].isoformat(), **r["metrics"]} for r in c.execute(text("""SELECT DISTINCT ON
        (item_id) item_id, day, metrics FROM content_item_stats WHERE item_id = ANY(:ids)
      ORDER BY item_id, day DESC"""), {"ids": [r["id"] for r in rows if r["app_id"] is not None]}).mappings()}
    last_day = c.scalar(text("""SELECT max(day) FROM biz_search_terms t
      WHERE t.source_id IN (SELECT ds.id FROM data_sources ds WHERE ds.deleted_at IS NULL)"""))
    out = []
    for r in rows:
        post = posts.get(str(r["id"]))
        state, went_out = _state(r, post)
        sold = orders.get(r["campaign"])
        item = {k: (str(v) if isinstance(v, UUID) else v) for k, v in r.items()}
        if r["channel"] in APP_CHANNELS or r["app_id"] is not None:
            # ONE-156/159/190: an item an app took (or a video / OA post, which only an app makes) is made and posted
            # in the app; its state here is whether an app took it and whether the app said it posted it.
            state = ("skipped" if r["status"] == "skipped" else "posted" if r["posted_at"]
                     else "in_app" if r["app_id"] else "planned")
            went_out = r["posted_at"].astimezone(UTC).date() if r["posted_at"] else None
        if r["status"] == "proposed":
            state, went_out = "proposed", None  # ONE-239: waits for the owner's approval of the whole plan
        if r["channel"] == "video":
            item["script_brief"] = script_brief(item)
        item |= {"state": state, "went_out_on": went_out,
                 "approval_id": str(post["approval_id"]) if post else None,
                 "orders_with_code": int(sold["orders"]) if sold else 0,
                 "revenue_with_code_minor": int(sold["revenue_minor"]) if sold else 0,
                 "search": _search(c, post["slug"], went_out, last_day) if post and went_out and SLUG.fullmatch(post["slug"] or "") else None,
                 "facebook": _engagement(engagement.get(post["post_id"])) if post and r["channel"] == "facebook_page" and went_out
                 else None,
                 "video": videos.get(r["id"]) if r["channel"] == "video" else None,
                 "zalo_oa": oa.get(r["id"]) if r["channel"] == "zalo_oa" else None,
                 "app_stats": stats.get(r["id"])}
        out.append(item)
    return out


def _video_results(c, rows):
    """{item id: {app_name, posts, views, months}} from the figures the app that took each video reported for the
    record it named (app_results kind any, ext_id = app_ref): posts_video and video_views summed over the months."""
    if not rows:
        return {}
    found = c.execute(text("""SELECT i.id, a.name AS app_name,
        coalesce(sum((r.metrics->>'posts_video')::bigint), 0) AS posts,
        coalesce(sum((r.metrics->>'video_views')::bigint), 0) AS views, count(r.id) AS months
      FROM content_plan_items i JOIN connected_apps a ON a.id = i.app_id
      LEFT JOIN app_results r ON r.app_id = i.app_id AND r.ext_id = i.app_ref
      WHERE i.id = ANY(:ids) GROUP BY i.id, a.name"""), {"ids": [r["id"] for r in rows]}).mappings()
    return {f["id"]: {"app_name": f["app_name"], "posts": int(f["posts"]), "views": int(f["views"]),
                      "reported": f["months"] > 0} for f in found}


def _oa_results(c, rows):
    """{item id: {app_name, posts, broadcasts, reported}} from the figures the app that took each Zalo OA post
    reported for its record (ext_id = app_ref): oa_posts and oa_broadcasts summed over the months."""
    if not rows:
        return {}
    found = c.execute(text("""SELECT i.id, a.name AS app_name,
        coalesce(sum((r.metrics->>'oa_posts')::bigint), 0) AS posts,
        coalesce(sum((r.metrics->>'oa_broadcasts')::bigint), 0) AS broadcasts, count(r.id) AS months
      FROM content_plan_items i JOIN connected_apps a ON a.id = i.app_id
      LEFT JOIN app_results r ON r.app_id = i.app_id AND r.ext_id = i.app_ref
      WHERE i.id = ANY(:ids) GROUP BY i.id, a.name"""), {"ids": [r["id"] for r in rows]}).mappings()
    return {f["id"]: {"app_name": f["app_name"], "posts": int(f["posts"]), "broadcasts": int(f["broadcasts"]),
                      "reported": f["months"] > 0} for f in found}


# ---- the marketing app's side (key with content.read, ONE-156) --------------------------------------------------

APP_KEYS = ("id", "planned_on", "topic", "product", "keyword", "key_message", "cta", "platforms", "campaign",
            "status", "app_ref", "script_brief")
OA_APP_KEYS = ("id", "planned_on", "topic", "product", "keyword", "key_message", "cta", "campaign", "status",
               "app_ref", "broadcast")
GOOGLE_APP_KEYS = tuple(k for k in OA_APP_KEYS if k != "broadcast")
POST_APP_KEYS = ("id", "planned_on", "topic", "keyword", "campaign", "status", "app_ref")


def for_app(c, app, first, channel="video"):
    """Video (or, ONE-159, Zalo OA) items of one month for the app: every item, skipped ones too (so the app can
    stop what it made), with `app_ref` only when this app took it. ONE-239: items of a plan the owner has not approved
    are left out. Code computes the script brief; nothing about customers."""
    if channel not in CHANNELS:
        raise ValueError(channel)
    rows = c.execute(text(f"""SELECT {COLUMNS} FROM content_plan_items WHERE month=:m AND channel=:ch
        AND status <> 'proposed' AND (action_plan_id IS NULL OR EXISTS (SELECT 1 FROM action_plans p WHERE p.id = action_plan_id
          AND p.status = 'approved'))
      ORDER BY planned_on, id"""), {"m": first, "ch": channel}).mappings().all()
    keys = {"video": APP_KEYS, "zalo_oa": OA_APP_KEYS, "google_business": GOOGLE_APP_KEYS}.get(channel, POST_APP_KEYS)
    live = has_live_posts(c, [r["id"] for r in rows]) if channel in ACTION_TYPES else set()
    out = []
    for r in rows:
        item = {k: (str(v) if isinstance(v, UUID) else v) for k, v in r.items()}
        if channel == "video":
            item["script_brief"] = script_brief(item)
        if r["app_id"] != app["app_id"]:
            item["app_ref"] = None
        # ONE-190: a website / Facebook item ONE already prepared a live post for is "taken" by ONE itself.
        other = r["app_id"] not in (None, app["app_id"]) or (r["app_id"] is None and r["id"] in live)
        out.append({k: item[k] for k in keys} | {"taken_by_other_app": other})
    return out


# A live post ONE prepared for an item: a pending approval not yet expired, or an approved one whose send did not
# fail. `{item}` is the SQL text of the item id as text. Shared by has_live_posts and plan_daily.run_late (review #401).
LIVE_POST_SQL = """EXISTS (SELECT 1 FROM approvals a
    LEFT JOIN outbound_actions o ON o.organization_id = a.organization_id AND o.approval_id = a.id
    WHERE a.action_payload->'source'->>'plan_item_id' = {item} AND a.action_payload->>'op' = 'publish'
      AND ((a.status = 'pending' AND a.expires_at > now())
           OR (a.status = 'approved' AND coalesce(o.status, 'pending') <> 'failed')))"""


def has_live_posts(c, item_ids):
    """Ids of the items (of those given) with a live post ONE prepared. One live post per item
    (outbound_api.plan_item)."""
    if not item_ids:
        return set()
    return set(c.execute(text(f"""SELECT x.id FROM unnest(CAST(:items AS uuid[])) AS x(id)
        WHERE {LIVE_POST_SQL.format(item="x.id::text")}"""), {"items": [str(i) for i in item_ids]}).scalars())


class Refused(Exception):
    """'not_found' (no video or OA item with this id in the app's organization), 'skipped', 'conflict', 'app_ref',
    'owner_skipped' (ONE-188: the app may not restore an item the owner skipped)."""


def accept(c, org, app, item_id, app_ref, ext_id_re):
    """The app records which of its records took a planned video or Zalo OA post. Same reference again is a no-op."""
    if not isinstance(app_ref, str) or not ext_id_re.fullmatch(app_ref):
        raise Refused("app_ref")
    row = c.execute(text("""SELECT channel, status, app_id, app_ref FROM content_plan_items WHERE id=:id FOR UPDATE"""),
                    {"id": item_id}).mappings().first()
    if row is None or row["channel"] not in CHANNELS or row["status"] == "proposed":
        raise Refused("not_found")  # ONE-239: a proposed item does not exist for an app
    if row["app_id"] == app["app_id"] and row["app_ref"] == app_ref:
        return "accepted"
    if row["app_id"] is not None:
        raise Refused("conflict")
    if row["status"] == "skipped":
        raise Refused("skipped")
    if row["channel"] in ACTION_TYPES and has_live_posts(c, [item_id]):
        raise Refused("conflict")  # ONE-190: ONE already prepared this website / Facebook post
    if c.scalar(text("SELECT EXISTS(SELECT 1 FROM content_plan_items WHERE app_id=:app AND app_ref=:ref)"),
                {"app": app["app_id"], "ref": app_ref}):
        raise Refused("conflict")
    c.execute(text("""UPDATE content_plan_items SET app_id=:app, app_ref=:ref, accepted_at=now(), updated_at=now()
      WHERE id=:id"""), {"app": app["app_id"], "ref": app_ref, "id": item_id})
    audit.record(c, org, "content_plan.app_accept", actor_type="system", target_type="content_plan_item",
                 target_id=item_id, metadata={"app_id": str(app["app_id"])})
    return "accepted"


def settle_status(values, by_app, reason=None):
    """What else changes with the status, for the owner's Bỏ qua (change_item) and the app's skip alike: skipping a
    Zalo OA post frees its broadcast place. Restoring does not bring the broadcast back; the owner marks it again.
    ONE-188: `skipped_by_app` records whether the app skipped it (only then may the app restore it).
    ONE-240: `reason` (SKIP_REASONS) is why it did."""
    if values["status"] == "skipped":
        values["broadcast"] = False
    values["skipped_by_app"] = values["status"] == "skipped" and by_app
    values["skip_reason"] = reason if values["skipped_by_app"] else None


def app_set_status(c, org, app, item_id, app_ref, status, ext_id_re, reason=None):
    """The app that took a video or Zalo OA item marks it skipped (its user dropped the video) or planned again.
    Only that app, with the same reference, sees the item here: any other case is 'not_found', so an app learns
    nothing about another app's items. Same status again is a no-op. ONE-182 (app PR DICH-VU-SEO #218)."""
    if status not in ("skipped", "planned"):
        raise ValueError(status)
    if not isinstance(app_ref, str) or not ext_id_re.fullmatch(app_ref):
        raise Refused("app_ref")
    row = c.execute(text("""SELECT channel, status, broadcast, skipped_by_app, app_id, app_ref FROM content_plan_items
      WHERE id=:id FOR UPDATE"""), {"id": item_id}).mappings().first()
    if (row is None or row["channel"] not in CHANNELS or row["app_id"] != app["app_id"]
            or row["app_ref"] != app_ref):
        raise Refused("not_found")
    if row["status"] == status:
        return status
    if status == "planned" and not row["skipped_by_app"]:
        raise Refused("owner_skipped")  # ONE-188: the owner skipped it on ONE; only the owner restores it
    values = {"status": status, "broadcast": row["broadcast"]}
    settle_status(values, by_app=True, reason=reason)
    c.execute(text("""UPDATE content_plan_items SET status=:status, broadcast=:broadcast,
      skipped_by_app=:skipped_by_app, skip_reason=:skip_reason, updated_at=now() WHERE id=:id"""), values | {"id": item_id})
    audit.record(c, org, "content_plan.app_skip" if status == "skipped" else "content_plan.app_unskip",
                 actor_type="system", target_type="content_plan_item", target_id=item_id,
                 metadata={"app_id": str(app["app_id"]), "app_ref": app_ref, **({"reason": reason} if values["skip_reason"] else {})})
    return status


def mark_posted(c, org, app, item_id, app_ref, url, ext_id_re):
    """ONE-190: the app that took an item says it posted it, with the public link when it has one (None: posted by
    hand without a link). The first report sets the time; a later one may only add or correct the link. Nothing new
    (same link, or no link) is a no-op. Only the taking app with the same reference sees
    the item ('not_found' otherwise); an item the app itself skipped is refused ('skipped'). ONE-215: a post that went out
    before the app heard that the owner skipped its item is still a post, so the report takes the item back into the plan (its figures would be lost otherwise)."""
    if not isinstance(app_ref, str) or not ext_id_re.fullmatch(app_ref):
        raise Refused("app_ref")
    if url is not None and (not isinstance(url, str) or not POST_URL.fullmatch(url)):
        raise Refused("url")
    row = c.execute(text("""SELECT status, skipped_by_app, app_id, app_ref, posted_at, post_url FROM content_plan_items
      WHERE id=:id FOR UPDATE"""), {"id": item_id}).mappings().first()
    if row is None or row["app_id"] != app["app_id"] or row["app_ref"] != app_ref:
        raise Refused("not_found")
    if row["skipped_by_app"]:
        raise Refused("skipped")
    back = row["status"] == "skipped"
    if not back and row["posted_at"] is not None and url in (None, row["post_url"]):
        return row["posted_at"]
    posted_at = c.scalar(text("""UPDATE content_plan_items SET posted_at = coalesce(posted_at, now()),
      status = 'planned', skipped_by_app = false, skip_reason = NULL, post_url = coalesce(:url, post_url), updated_at=now() WHERE id=:id RETURNING posted_at"""),
                         {"url": url, "id": item_id})
    audit.record(c, org, "content_plan.app_posted", actor_type="system", target_type="content_plan_item",
                 target_id=item_id, metadata={"app_id": str(app["app_id"]), "app_ref": app_ref,
                                              "first": row["posted_at"] is None, **({"back": True} if back else {})})
    return posted_at


def _state(item, post):
    """(state, day the post went out or None). Delivery wins over approval; skipped only without a post."""
    if post is None:
        return ("skipped" if item["status"] == "skipped" else "planned"), None
    if post["delivery"] == "sent":
        moment = post["delivered_at"]
        if post["publish_at"]:
            try:
                moment = max(moment, datetime.fromisoformat(post["publish_at"]))
            except (TypeError, ValueError):
                pass
        return "sent", moment.astimezone(UTC).date()
    if post["delivery"] in ("failed", "needs_reconciliation"):
        return post["delivery"], None
    if post["delivery"] in ("pending", "sending"):
        return "approved", None
    if post["approval_status"] == "pending":
        return ("expired" if post["expired"] else "awaiting_approval"), None
    return post["approval_status"], None


def _engagement(row):
    """Reactions, comments, shares (and views, clicks when Facebook still serves them) of one post, or None
    until the Facebook Page read source has synced it."""
    if row is None:
        return None
    return {k: row[k] for k in ("reactions", "comments", "shares", "views", "clicks")} | {"synced_at": row["synced_at"]}


def _search(c, slug, went_out, last_day):
    """Search Console clicks and impressions of the post's own page (path ends with its slug), per window.
    `complete` is false while Search Console data does not yet cover the whole window."""
    result = {}
    for days in MEASURE_DAYS:
        row = c.execute(text("""SELECT coalesce(sum(clicks), 0) AS clicks, coalesce(sum(impressions), 0) AS impressions
          FROM biz_search_terms t WHERE t.day >= :start AND t.day < :stop
            AND t.source_id IN (SELECT ds.id FROM data_sources ds WHERE ds.deleted_at IS NULL)
            AND rtrim(split_part(split_part(t.page, '#', 1), '?', 1), '/') LIKE :tail"""),
            {"start": went_out, "stop": went_out + timedelta(days=days), "tail": "%/" + slug}).mappings().first()
        result[f"days_{days}"] = {"clicks": int(row["clicks"]), "impressions": int(row["impressions"]),
                                  "complete": last_day is not None and last_day >= went_out + timedelta(days=days - 1)}
    return result

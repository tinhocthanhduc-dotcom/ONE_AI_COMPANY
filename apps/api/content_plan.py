"""Monthly content calendar and its results (ONE-050, ADR-0006 D5). Level A: internal only.

- POST /org/content-plan (admin+): code builds one month's plan, N website posts and M Facebook
  posts a week, spread over the remaining days, with Search Console opportunity keywords and
  best-selling products as topics. No model, nothing leaves the system.
- POST /org/content-plan/items/{id} (admin+): change the day, topic or keyword, or skip an item.
- GET /org/content-plan?month=YYYY-MM (admin+, like metrics: revenue, best sellers, search terms): items with results computed here: approval and
  delivery state of the post prepared from the item, Search Console clicks/impressions of the post's
  page (WordPress, by slug) 7 and 30 days after it went out, Facebook engagement of the post (PR2, from
  the facebook_page read source) and orders carrying the item's code.

"Orders with the code" is a sure match. Search clicks are the post's own page. Nothing here says a
post caused a sale; the web page states that.
"""
import calendar
import re
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import audit
import biz_metrics
import campaign
import model_input
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from tenant import TenantContext, tenant_transaction

router = APIRouter(prefix="/org/content-plan")
CHANNELS = ("wordpress", "facebook_page")
ACTION_TYPES = {"wordpress": "outbound.wordpress", "facebook_page": "outbound.facebook_page"}
MONTH = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
MAX_MONTHS_AHEAD = 2
MAX_WEB_PER_WEEK = 7
MAX_FB_PER_WEEK = 14
TOPIC_CHARS = 300
KEYWORD_CHARS = 200
PRODUCT_DAYS = 90
TOPIC_SOURCES = 10
MEASURE_DAYS = (7, 30)
COLUMNS = "id, month, planned_on, channel, topic, keyword, campaign, status, created_at, updated_at"
SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_CONTROLS = re.compile(r"[\x00-\x1f\x7f-\x9f  ]")
GENERIC = {"wordpress": "Bài giới thiệu cửa hàng và dịch vụ", "facebook_page": "Tin ngắn về cửa hàng và dịch vụ"}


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


def plan_days(first, today, per_week):
    """Days of the month after `today`, `per_week` per calendar week (Monday first), spread inside each week."""
    last = date(first.year, first.month, calendar.monthrange(first.year, first.month)[1])
    start = max(first, today + timedelta(days=1))
    weeks = {}
    day = start
    while day <= last:
        weeks.setdefault(day.isocalendar()[:2], []).append(day)
        day += timedelta(days=1)
    chosen = []
    for days in weeks.values():
        # A partial week gets its share, rounded half up, so a 3-day tail of a 7-per-week plan still has 3.
        count = per_week if len(days) == 7 else (per_week * len(days) * 2 + 7) // 14
        chosen += spread(days, count)
    return chosen


def topic_sources(engine, org):
    """(keywords, products) as cleaned labels, from figures computed by code. Search queries and product
    names are strangers' text: cleaned (model_input) and cut, used as data only."""
    with biz_metrics.snapshot_transaction(engine, TenantContext(org)) as conn:
        found = biz_metrics.search_opportunities(conn)
        tz = biz_metrics._timezone(conn)
        today = datetime.now(ZoneInfo(tz)).date()
        params = {"start": today - timedelta(days=PRODUCT_DAYS - 1), "stop": today + timedelta(days=1), "tz": tz,
                  "cancelled": list(biz_metrics.CANCELLED)}
        items, _more = biz_metrics._top_products(conn, params)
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
        if p and model_input.REDACTED not in p and p not in products:
            products.append(p)
    return keywords[:TOPIC_SOURCES], products[:TOPIC_SOURCES], today


def build_items(first, today, web_per_week, fb_per_week, keywords, products):
    """The plan as dicts (planned_on, channel, topic, keyword). Website posts lead with keywords
    (search traffic), Facebook posts with products; both fall back to the other list, then a generic topic."""
    def topics(channel):
        ordered = ([("kw", k) for k in keywords] + [("p", p) for p in products]) if channel == "wordpress" \
            else ([("p", p) for p in products] + [("kw", k) for k in keywords])
        return ordered or [("g", GENERIC[channel])]

    items = []
    for channel, per_week in (("wordpress", web_per_week), ("facebook_page", fb_per_week)):
        pool = topics(channel)
        for n, day in enumerate(plan_days(first, today, per_week)):
            kind, label = pool[n % len(pool)]
            if kind == "kw":
                topic, keyword = f"Bài về từ khóa: {label}", label
            elif kind == "p":
                topic, keyword = f"Giới thiệu sản phẩm: {label}", None
            else:
                topic, keyword = label, None
            items.append({"planned_on": day, "channel": channel, "topic": topic[:TOPIC_CHARS], "keyword": keyword})
    items.sort(key=lambda i: (i["planned_on"], i["channel"]))
    return items


class PlanCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    month: str = Field(min_length=7, max_length=7)
    web_per_week: int = Field(ge=0, le=MAX_WEB_PER_WEEK)
    facebook_per_week: int = Field(ge=0, le=MAX_FB_PER_WEEK)


class ItemChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    planned_on: date | None = None
    topic: str | None = Field(default=None, max_length=TOPIC_CHARS)
    keyword: str | None = Field(default=None, max_length=KEYWORD_CHARS)
    status: Literal["planned", "skipped"] | None = None


@router.post("", status_code=201)
@access("admin")
def create_plan(data: PlanCreate, request: Request):
    s = request.state.session
    org = s["organization_id"]
    try:
        first = parse_month(data.month)
    except ValueError:
        raise HTTPException(422, "Invalid month") from None
    if data.web_per_week + data.facebook_per_week == 0:
        raise HTTPException(422, "Nothing to plan")
    keywords, products, today = topic_sources(_engine(), org)
    this_month = today.replace(day=1)
    if not this_month <= first <= add_months(this_month, MAX_MONTHS_AHEAD):
        raise HTTPException(422, "Month out of range")
    items = build_items(first, today, data.web_per_week, data.facebook_per_week, keywords, products)
    if not items:
        raise HTTPException(422, "No days left in this month")
    with _tx(org) as c:
        c.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": f"content-plan:{org}"})
        if c.scalar(text("SELECT EXISTS(SELECT 1 FROM content_plan_items WHERE month=:m)"), {"m": first}):
            raise HTTPException(409, "Plan exists")
        for item in items:
            c.execute(text("""INSERT INTO content_plan_items(id,organization_id,month,planned_on,channel,topic,keyword,
              campaign,created_by) VALUES (:id,:org,:m,:d,:ch,:t,:k,:code,:by)"""),
              {"id": uuid4(), "org": org, "m": first, "d": item["planned_on"], "ch": item["channel"],
               "t": item["topic"], "k": item["keyword"], "code": campaign.new_code(), "by": s["user_id"]})
        audit.record(c, org, "content_plan.create", actor_id=s["user_id"], target_type="content_plan", target_id=None,
                     request=request, metadata={"month": data.month, "items": len(items),
                                                "web_per_week": data.web_per_week,
                                                "facebook_per_week": data.facebook_per_week,
                                                "keywords": len(keywords), "products": len(products)})
        return {"month": data.month, "items": _items(c, first)}


@router.post("/items/{item_id}")
@access("admin")
def change_item(item_id: UUID, data: ItemChange, request: Request):
    s = request.state.session
    org = s["organization_id"]
    with _tx(org) as c:
        row = c.execute(text(f"SELECT {COLUMNS} FROM content_plan_items WHERE id=:id FOR UPDATE"),
                        {"id": item_id}).mappings().first()
        if row is None:
            raise HTTPException(404, "Not found")
        values = {"planned_on": row["planned_on"], "topic": row["topic"], "keyword": row["keyword"], "status": row["status"]}
        if data.planned_on is not None:
            if data.planned_on.replace(day=1) != row["month"]:
                raise HTTPException(422, "Day must stay in the plan's month")
            values["planned_on"] = data.planned_on
        if data.topic is not None:
            values["topic"] = clean_label(data.topic, TOPIC_CHARS)
            if not values["topic"]:
                raise HTTPException(422, "Topic is required")
        if data.keyword is not None:
            values["keyword"] = clean_label(data.keyword, KEYWORD_CHARS) or None
        if data.status is not None:
            values["status"] = data.status
        c.execute(text("""UPDATE content_plan_items SET planned_on=:planned_on, topic=:topic, keyword=:keyword,
          status=:status, updated_at=now() WHERE id=:id"""), values | {"id": item_id})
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
        return {"month": month, "items": _items(c, first)}


def _items(c, first):
    """Items of one month with results computed from outbound actions, Search Console rows and orders."""
    rows = c.execute(text(f"SELECT {COLUMNS} FROM content_plan_items WHERE month=:m ORDER BY planned_on, channel, id"),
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
    last_day = c.scalar(text("""SELECT max(day) FROM biz_search_terms t
      WHERE t.source_id IN (SELECT ds.id FROM data_sources ds WHERE ds.deleted_at IS NULL)"""))
    out = []
    for r in rows:
        post = posts.get(str(r["id"]))
        state, went_out = _state(r, post)
        sold = orders.get(r["campaign"])
        item = {k: (str(v) if isinstance(v, UUID) else v) for k, v in r.items()}
        item |= {"state": state, "went_out_on": went_out,
                 "approval_id": str(post["approval_id"]) if post else None,
                 "orders_with_code": int(sold["orders"]) if sold else 0,
                 "revenue_with_code_minor": int(sold["revenue_minor"]) if sold else 0,
                 "search": _search(c, post["slug"], went_out, last_day) if post and went_out and SLUG.fullmatch(post["slug"] or "") else None,
                 "facebook": _engagement(engagement.get(post["post_id"])) if post and r["channel"] == "facebook_page" and went_out
                 else None}
        out.append(item)
    return out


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

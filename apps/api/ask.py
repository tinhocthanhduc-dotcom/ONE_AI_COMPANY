"""Ask ONE in plain words (ONE-228, DATA-CONTRACT §152): a question → one entry of a fixed catalogue → figures from the
synced data. No model: words pick the entry, code computes every figure, and the answer always says how the question was
understood and when the figures were read. A question outside the catalogue gets suggestions, never a guess.

Read only. `web_only` entries (profit, cost of goods) and cost figures never leave through the app endpoint (Zalo).
"""
import re
import unicodedata
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import app_pl
import biz_metrics
import kpis
import repair_p4
import restock_p7
import support
from sqlalchemy import text

MAX_QUESTION = 200
TOP = 10
STALE = timedelta(hours=24)
MAX_CUSTOMERS = 50_000
QUIET_DAYS, QUIET_MAX_DAYS = 60, 365
SLOW_DAYS = 90
_LIVE = biz_metrics._LIVE
_SALE = f"NOT {biz_metrics._CANCELLED_SQL.format(col='o.status')} AND {_LIVE.format(t='o')}"


# ---- words --------------------------------------------------------------------------------------------------------

def _plain(value):
    return "".join(c for c in unicodedata.normalize("NFD", value) if not unicodedata.combining(c)).replace("đ", "d")


def _tokens(question):
    """(as typed in lower case, without accents), word by word. "nợ", "lãi" and "mình" become NO, LAI and MINH: without
    accents they are also "nó", "lại" and a customer called Minh. NO also counts in a question with no accents at all."""
    raw = re.findall(r"[^\W_]+", unicodedata.normalize("NFC", str(question or "")).lower())
    bare = all(_plain(w) == w for w in raw)
    marked = {"nợ": "NO", "lãi": "LAI", "mình": "MINH"} | ({"no": "NO"} if bare else {})
    return raw, [marked.get(w) or _plain(w) for w in raw], bare


def words(question):
    return " ".join(_tokens(question)[1])


def _has(s, pattern):
    return re.search(rf"\b(?:{pattern})\b", s) is not None


@dataclass(frozen=True)
class Period:
    start: date
    end: date
    label: str
    before: tuple | None = None  # the same length just before, to compare with


def _month(first, today, label=None):
    last = date(first.year + (first.month == 12), first.month % 12 + 1, 1) - timedelta(days=1)
    end = min(last, today)
    b_last = first - timedelta(days=1)
    b_first = b_last.replace(day=1)
    b_end = b_last if end == last else min(b_last, b_first + (end - first))
    return Period(first, end, label or f"tháng {first.month}/{first.year}", (b_first, b_end))


def _days(start, end, label):
    n = (end - start).days + 1
    return Period(start, end, label, (start - timedelta(days=n), start - timedelta(days=1)))


PERIOD = (r"hom nay|hom qua|tuan nay|tuan truoc|tuan roi|tuan qua|thang nay|thang truoc|thang roi|thang qua|quy nay|nam nay|"
          r"\d{1,3} ngay (?:qua|gan day|vua roi|truoc)|thang \d{1,2}(?: (?:nam )?20\d\d)?")


def period(s, today):
    """(Period or None when the question names none, the question without those words)."""
    m = re.search(rf"\b(?:trong )?({PERIOD})\b", s)
    if m is None:
        return None, s
    p, rest = m.group(1), (s[:m.start()] + " " + s[m.end():]).strip()
    monday = today - timedelta(days=today.weekday())
    if p == "hom nay":
        return _days(today, today, "hôm nay"), rest
    if p == "hom qua":
        return _days(today - timedelta(days=1), today - timedelta(days=1), "hôm qua"), rest
    if p == "tuan nay":
        return Period(monday, today, "tuần này", (monday - timedelta(days=7), today - timedelta(days=7))), rest
    if p.startswith("tuan"):
        return _days(monday - timedelta(days=7), monday - timedelta(days=1), "tuần trước"), rest
    if p == "thang nay":
        return _month(today.replace(day=1), today, "tháng này"), rest
    if p in ("thang truoc", "thang roi", "thang qua"):
        return _month((today.replace(day=1) - timedelta(days=1)).replace(day=1), today, "tháng trước"), rest
    if p == "quy nay":
        return Period(date(today.year, (today.month - 1) // 3 * 3 + 1, 1), today, "quý này"), rest
    if p == "nam nay":
        return Period(date(today.year, 1, 1), today, "năm nay"), rest
    numbers = [int(n) for n in re.findall(r"\d+", p)]
    if p.startswith("thang"):
        month, year = numbers[0], numbers[1] if len(numbers) > 1 else None
        if not 1 <= month <= 12:
            return None, s
        first = date(year or (today.year if month <= today.month else today.year - 1), month, 1)
        if first > today:
            return None, s
        return _month(first, today), rest
    if not 1 <= numbers[0] <= 366:
        return None, s
    return _days(today - timedelta(days=numbers[0] - 1), today, f"{numbers[0]} ngày qua"), rest


# Words around a name in a debt question; what is left between them is the customer's name. Compared with their accents
# when the question has any ("hàng" is not "Hằng", "chỉ" is not "Chi").
_FILLER = frozenset(re.findall(r"\w+", """ai anh ấy bạn báo bằng bên bị cả các cái cần cho chủ chú chưa có cô còn công cty cũ của
cũng cuối cứ đang đã đến để đi đó em gì giờ giúp hãy hay hiện hỏi khách khoản không là lại lâu lúc mà mình mỗi một nào này nay
nhà nhé nhỉ những ở ơi phải qua quá rồi sao số tại tất tiền tới tôi tổng trả tra trễ trong và vậy về với xem à ạ bác chị ông bà
hàng hạn hết hơn nhất nhiều nhiêu ít đơn vị biết từ thì"""))
_FILLER_BARE = frozenset(_plain(w) for w in _FILLER) - {"minh"}
_AROUND = re.compile(rf"\b(?:NO|cong ty|khach hang|bao nhieu|nhieu nhat|lon nhat|qua han|hien tai|hien nay|(?:trong )?(?:{PERIOD}))\b")


def customer_name(question):
    """The name in a debt question as (without accents, as typed): "công ty Hoàng Gia còn nợ bao nhiêu" → ("hoang gia",
    "hoàng gia"). None when it names nobody."""
    raw, plain, bare = _tokens(question)
    s = " ".join(plain)
    cut = [m.span() for m in _AROUND.finditer(s)]
    parts, at = [[]], 0
    for i, w in enumerate(plain):
        if any(a <= at < b for a, b in cut):
            parts.append([])
        else:
            parts[-1].append(i)
        at += len(w) + 1

    def filler(i):
        return plain[i].lower() in _FILLER_BARE if bare else raw[i] in _FILLER
    best = []
    for indexes in parts:
        while indexes and filler(indexes[0]):
            indexes.pop(0)
        while indexes and filler(indexes[-1]):
            indexes.pop()
        best = max(best, indexes, key=lambda x: sum(len(raw[i]) for i in x))
    name = " ".join(plain[i] for i in best).lower()
    return (name, " ".join(raw[i] for i in best)) if len(name) >= 2 else None


# ---- figures ------------------------------------------------------------------------------------------------------

def _vnd(minor):
    return f"{int(minor):,}".replace(",", ".") + " đ"


def _qty(value):
    return f"{biz_metrics._num(value):,}".replace(",", " ").replace(".", ",").replace(" ", ".")


def _name(value, empty="khách chưa khớp"):
    return support.mask(" ".join(str(value or empty).split())[:80])[0]


def _params(p, tz):
    return {"start": p.start, "stop": p.end + timedelta(days=1), "tz": tz, "cancelled": list(biz_metrics.CANCELLED), "n": TOP}


def _compare(now, before, label):
    if not before:
        return f"Kỳ liền trước ({label}) chưa có số để so."
    change = round((now - before) * 100 / before)
    word = "bằng" if change == 0 else f"{'tăng' if change > 0 else 'giảm'} {abs(change)}% so với"
    return f"{word[0].upper()}{word[1:]} kỳ liền trước ({label}: {_vnd(before)})."


def _span(a, b):
    return f"{a:%d/%m}" if a == b else f"{a:%d/%m}–{b:%d/%m}"


_DEBT = f"""SELECT c.id, c.display_name AS customer, c.external_id,
    sum(r.amount_minor - r.paid_minor)::bigint AS open,
    coalesce(sum(r.amount_minor - r.paid_minor) FILTER (WHERE r.due_date < (now() AT TIME ZONE :tz)::date), 0)::bigint AS overdue,
    max((now() AT TIME ZONE :tz)::date - r.due_date) AS days
  FROM biz_receivables r LEFT JOIN biz_customers c ON c.organization_id = r.organization_id AND c.id = r.customer_id
  WHERE {_LIVE.format(t="r")} AND r.amount_minor > r.paid_minor AND NOT {biz_metrics._CANCELLED_SQL.format(col="r.status")}
  GROUP BY c.id, c.display_name, c.external_id"""


def _debts(conn, x):
    return conn.execute(text(_DEBT), {"tz": x["tz"], "cancelled": list(biz_metrics.CANCELLED)}).mappings().all()


def _debt_row(r):
    late = f", quá hạn {_vnd(r['overdue'])}" + (f" ({r['days']} ngày)" if r["days"] and r["days"] > 0 else "") if r["overdue"] else ""
    return {"name": _name(r["customer"]), "value": _vnd(r["open"]) + late}


def debt_top(conn, x):
    rows = sorted(_debts(conn, x), key=lambda r: (-r["open"], str(r["id"])))
    total, late = sum(r["open"] for r in rows), sum(r["overdue"] for r in rows)
    if not rows:
        return ["Không khách nào đang nợ."], []
    return [f"{len(rows)} khách đang nợ {_vnd(total)}, trong đó quá hạn {_vnd(late)}."], [_debt_row(r) for r in rows]


def debt_overdue(conn, x):
    rows = sorted((r for r in _debts(conn, x) if r["overdue"]), key=lambda r: (-r["overdue"], str(r["id"])))
    if not rows:
        return ["Không có khoản nợ nào quá hạn."], []
    return ([f"{len(rows)} khách nợ quá hạn {_vnd(sum(r['overdue'] for r in rows))}."],
            [{"name": _name(r["customer"]), "value": f"{_vnd(r['overdue'])}, lâu nhất {r['days']} ngày"} for r in rows])


def debt_customer(conn, x):
    """Customers whose name holds the words asked (or whose code is exactly that), with what each owes now."""
    wanted, typed = x["name"]
    debts = {r["id"]: r for r in _debts(conn, x) if r["id"]}
    found = [(r.id, r.display_name) for r in conn.execute(text(f"""SELECT c.id, c.display_name, c.external_id FROM biz_customers c
        WHERE {_LIVE.format(t="c")} ORDER BY c.id LIMIT :n"""), {"n": MAX_CUSTOMERS})
             if f" {wanted} " in f" {words(r.display_name).lower()} " or wanted == str(r.external_id).lower()]
    if not found:
        return [f"Không thấy khách nào có tên “{typed}”. Thử gõ tên ngắn hơn hoặc mã khách."], []
    owing = sorted((debts[i] for i, _ in found if i in debts), key=lambda r: (-r["open"], str(r["id"])))
    if not owing:
        return ([f"{_name(found[0][1])} không nợ khoản nào." if len(found) == 1 else
                 f"Có {len(found)} khách tên “{typed}”, không ai đang nợ."], [])
    head = [] if len(found) == 1 else [f"Có {len(found)} khách tên “{typed}”, {len(owing)} khách đang nợ."]
    return head, [_debt_row(r) for r in owing]


def payables(conn, x):
    rows = conn.execute(text(f"""SELECT b.supplier_name, b.remaining_minor FROM biz_payables b
      WHERE b.remaining_minor > 0 AND {_LIVE.format(t="b")} ORDER BY b.remaining_minor DESC, b.id""")).mappings().all()
    if not rows:
        return ["Không thấy khoản nợ nhà cung cấp nào trong phần mềm."], []
    return ([f"Đang nợ {len(rows)} nhà cung cấp, tổng {_vnd(sum(r['remaining_minor'] for r in rows))}."],
            [{"name": _name(r["supplier_name"], "nhà cung cấp chưa rõ"), "value": _vnd(r["remaining_minor"])} for r in rows])


def revenue(conn, x):
    p = x["period"]
    now = biz_metrics._sales(conn, _params(p, x["tz"]))
    out = [f"Doanh thu {_vnd(now['revenue_minor'])} từ {now['orders']} đơn, {now['customers']} khách."]
    if now["orders"]:
        out.append(f"Trung bình {_vnd(now['average_order_minor'])} một đơn.")
    if p.before:
        before = biz_metrics._sales(conn, _params(Period(*p.before, ""), x["tz"]))
        out.append(_compare(now["revenue_minor"], before["revenue_minor"], _span(*p.before)))
    return out, []


def cash_in(conn, x):
    p = x["period"]
    now = biz_metrics._cash_in(conn, _params(p, x["tz"]))
    out = [f"Đã thu {_vnd(now['received_minor'])} qua {now['receipts']} phiếu thu."]
    if now["pending_items"]:
        out.append(f"Còn {now['pending_items']} báo thu chờ xác nhận, {_vnd(now['pending_minor'])}.")
    if p.before:
        before = biz_metrics._cash_in(conn, _params(Period(*p.before, ""), x["tz"]))
        out.append(_compare(now["received_minor"], before["received_minor"], _span(*p.before)))
    return out, []


def top_products(conn, x):
    rows, _ = biz_metrics._top_products(conn, _params(x["period"], x["tz"]))
    rows = [r for r in rows if r["key"] != "unmatched"]
    return ([] if rows else ["Chưa bán mặt hàng nào trong kỳ này."],
            [{"name": _name(r["label"], "hàng chưa có tên"), "value": f"{_vnd(r['revenue_minor'])}, {_qty(r['units'])} cái"} for r in rows])


def top_customers(conn, x):
    rows = conn.execute(text(f"""SELECT c.display_name AS customer, sum(o.total_minor)::bigint AS total, count(*) AS orders
      FROM biz_orders o JOIN biz_customers c ON c.organization_id = o.organization_id AND c.id = o.customer_id
      WHERE {biz_metrics._WINDOW} AND {_SALE} GROUP BY c.id, c.display_name ORDER BY total DESC, c.id LIMIT :n"""),
                        _params(x["period"], x["tz"])).mappings().all()
    return ([] if rows else ["Chưa có khách nào mua trong kỳ này."],
            [{"name": _name(r["customer"]), "value": f"{_vnd(r['total'])}, {r['orders']} đơn"} for r in rows])


def quiet_customers(conn, x):
    rows = conn.execute(text(f"""WITH h AS (SELECT o.customer_id, count(*) AS orders, sum(o.total_minor)::bigint AS total,
          floor(extract(epoch FROM now() - max(o.ordered_at)) / 86400)::int AS days
        FROM biz_orders o WHERE o.customer_id IS NOT NULL AND {_SALE} GROUP BY o.customer_id)
      SELECT c.display_name AS customer, h.* FROM h JOIN biz_customers c ON c.id = h.customer_id
      WHERE h.orders >= 2 AND h.days BETWEEN :quiet AND :most ORDER BY h.total DESC, c.id"""),
                        {"cancelled": list(biz_metrics.CANCELLED), "quiet": QUIET_DAYS, "most": QUIET_MAX_DAYS}).mappings().all()
    if not rows:
        return [f"Không có khách mua từ 2 đơn nào ngừng quá {QUIET_DAYS} ngày."], []
    return ([f"{len(rows)} khách từng mua từ 2 đơn, đã hơn {QUIET_DAYS} ngày chưa mua lại. Khách mua nhiều xếp trước."],
            [{"name": _name(r["customer"]), "value": f"{r['days']} ngày, từng mua {_vnd(r['total'])}"} for r in rows])


def restock(conn, x):
    groups = restock_p7.plan(conn)
    lines = [(g["name"], line) for g in groups.values() for line in g["lines"]]
    if not lines:
        return ["Không có mã nào sắp hết."], []
    return ([f"{len(lines)} mã nên nhập, từ {len(groups)} nhà cung cấp."],
            [{"name": f"{line['code']} {line['label']}".strip(), "value": f"nhập {_qty(line['quantity'])}, còn {_qty(line['free'])}"
              + (f" ({name})" if name else "")} for name, line in lines])


def slow_stock(conn, x):
    first = conn.scalar(text(f"SELECT min(o.ordered_at) FROM biz_orders o WHERE {_LIVE.format(t='o')}"))
    if first is None or first > x["now"] - timedelta(days=SLOW_DAYS):
        return [f"Dữ liệu bán hàng chưa đủ {SLOW_DAYS} ngày nên ONE chưa nói được hàng nào bán chậm."], []
    rows = conn.execute(text(f"""WITH stock AS (SELECT product_id, sum(quantity) AS qty FROM (
          SELECT DISTINCT ON (i.product_id, coalesce(i.warehouse, '')) i.product_id, i.quantity FROM biz_inventory i
          WHERE i.product_id IS NOT NULL AND {_LIVE.format(t="i")}
          ORDER BY i.product_id, coalesce(i.warehouse, ''), i.snapshot_at DESC, i.id) l GROUP BY product_id)
      SELECT p.code, p.name, s.qty, round(s.qty * p.cost_minor)::bigint AS value FROM stock s
      JOIN biz_products p ON p.id = s.product_id AND {_LIVE.format(t="p")}
      WHERE s.qty > 0 AND NOT EXISTS (SELECT 1 FROM biz_order_lines l JOIN biz_orders o ON o.id = l.order_id
          WHERE l.product_id = s.product_id AND o.ordered_at > now() - make_interval(days => :d) AND {_SALE})
        AND NOT EXISTS (SELECT 1 FROM biz_service_lines v JOIN biz_service_tickets t ON t.id = v.ticket_id
          WHERE v.product_id = s.product_id AND {_LIVE.format(t="v")} AND t.status IN ('open', 'completed')
            AND coalesce(t.completed_at, t.priced_at, t.opened_at) > now() - make_interval(days => :d))
      ORDER BY value DESC NULLS LAST, s.qty DESC, p.id"""),
                        {"d": SLOW_DAYS, "cancelled": list(biz_metrics.CANCELLED)}).mappings().all()
    if not rows:
        return [f"Mã nào còn trong kho cũng có bán hoặc dùng trong {SLOW_DAYS} ngày qua."], []
    head = f"{len(rows)} mã còn trong kho mà {SLOW_DAYS} ngày qua không bán, không dùng"
    if x["costs"]:
        head += f", theo giá vốn khoảng {_vnd(sum(r['value'] or 0 for r in rows))}"
    return [head + "."], [{"name": _name(f"{r['code'] or ''} {r['name'] or ''}", "hàng chưa có tên"), "value": f"còn {_qty(r['qty'])}"
                           + (f", {_vnd(r['value'])}" if x["costs"] and r["value"] is not None else "")} for r in rows]


def stock_value(conn, x):
    v = biz_metrics._inventory(conn)
    out = [f"Tồn kho theo giá vốn khoảng {_vnd(v['value_at_cost_minor'])} ({v['costed_items']}/{v['items']} dòng có giá vốn)."]
    return [*out, f"{v['out_of_stock']} dòng đã hết hàng" + (f", {v['negative']} dòng âm kho." if v["negative"] else ".")], []


def profit(conn, x):
    first = x["period"].start.replace(day=1)
    row = app_pl.months(conn, first, first).get(first.strftime("%Y-%m"))
    if row is None:
        return ["Phần mềm bán hàng chưa gửi bảng lãi lỗ của tháng này cho ONE."], []
    rows = [{"name": name, "value": _vnd(row[key])} for key, name in
            (("revenue_minor", "Doanh thu"), ("cost_minor", "Giá vốn"), ("gross_minor", "Lãi gộp"), ("payroll_minor", "Lương"),
             ("expenses_minor", "Chi phí"), ("other_minor", "Khoản khác")) if row[key] is not None]
    word = "Lãi" if row["net_minor"] >= 0 else "Lỗ"
    return [f"{word} ròng tháng {first.month}/{first.year}: {_vnd(abs(row['net_minor']))}, theo bảng lãi lỗ của phần mềm bán hàng."], rows


def service(conn, x):
    v = biz_metrics._service(conn, _params(x["period"], x["tz"]))
    return [f"Nhận {v['opened']} phiếu, xong {v['completed']} phiếu, tiền phiếu xong {_vnd(v['completed_total_minor'])}.",
            f"Đang mở {v['open_now']} phiếu, {v['open_over_7_days']} phiếu đã quá 7 ngày."], []


def _jobs(rows, head, empty, value):
    return ([head.format(n=len(rows))] if rows else [empty],
            [{"name": f"{j['number'] or 'Phiếu'} · {_name(j['customer'])}", "value": value(j)} for j in rows])


def repair_quotes(conn, x):
    return _jobs(repair_p4.waiting_quotes(conn), "{n} báo giá sửa chờ khách từ 3 ngày.", "Không có báo giá sửa nào chờ khách quá 3 ngày.",
                 lambda j: f"{j['days']} ngày" + (f", {_vnd(j['quote_minor'])}" if j["quote_minor"] else ""))


def machines_ready(conn, x):
    return _jobs(repair_p4.ready_machines(conn), "{n} máy sửa xong chờ khách lấy từ 3 ngày.", "Không có máy nào chờ khách lấy quá 3 ngày.",
                 lambda j: f"{j['days']} ngày")


def late_jobs(conn, x):
    return _jobs(repair_p4.late_jobs(conn), "{n} phiếu sửa trễ hẹn quá 1 ngày.", "Không có phiếu sửa nào trễ hẹn quá 1 ngày.",
                 lambda j: f"trễ {j['days']} ngày")


def warranty(conn, x):
    rows = repair_p4.warranties(conn)
    return ([f"{len(rows)} khách có máy hết bảo hành trong 14 ngày tới."] if rows else ["Không có máy nào hết bảo hành trong 14 ngày tới."],
            [{"name": _name(w["customer"]), "value": f"{w['machines']} máy, sớm nhất {w['until']:%d/%m/%Y}"} for w in rows])


def late_work(conn, x):
    rows = conn.execute(text("""SELECT title, department, floor(extract(epoch FROM now() - step_due_at) / 86400)::int AS days
      FROM cases WHERE status = 'open' AND step_due_at < now() ORDER BY step_due_at, id""")).mappings().all()
    return ([f"{len(rows)} Việc đang quá hạn, trễ nhất xếp trước."] if rows else ["Không có Việc nào quá hạn."],
            [{"name": _name(r["title"], "Việc"), "value": f"trễ {r['days']} ngày" if r["days"] else "trễ hôm nay"} for r in rows])


# ---- the catalogue ------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Question:
    key: str
    title: str        # how ONE says it back; also a question it understands
    answer: object
    entity: str | None  # the data source the figures come from
    href: str
    timed: bool = False
    web_only: bool = False


CATALOGUE = {q.key: q for q in (
    Question("debt_top", "Khách nào đang nợ nhiều nhất", debt_top, "receivables", "/metrics"),
    Question("debt_overdue", "Khách nào nợ quá hạn", debt_overdue, "receivables", "/metrics"),
    Question("debt_customer", "Một khách đang nợ bao nhiêu", debt_customer, "receivables", "/metrics"),
    Question("revenue", "Doanh thu bao nhiêu", revenue, "orders", "/metrics", timed=True),
    Question("cash_in", "Đã thu bao nhiêu tiền", cash_in, "receipts", "/metrics", timed=True),
    Question("top_products", "Hàng nào bán chạy nhất", top_products, "order_lines", "/metrics", timed=True),
    Question("top_customers", "Khách nào mua nhiều nhất", top_customers, "orders", "/metrics", timed=True),
    Question("quiet_customers", "Khách nào lâu không mua lại", quiet_customers, "orders", "/repurchase"),
    Question("restock", "Cần nhập hàng gì", restock, "inventory", "/restock"),
    Question("slow_stock", "Hàng nào tồn lâu không bán", slow_stock, "inventory", "/restock"),
    Question("payables", "Mình đang nợ nhà cung cấp bao nhiêu", payables, "inventory", "/restock"),
    Question("repair_quotes", "Báo giá sửa nào khách chưa trả lời", repair_quotes, "service_tickets", "/repairs"),
    Question("machines_ready", "Máy nào sửa xong khách chưa lấy", machines_ready, "service_tickets", "/repairs"),
    Question("late_jobs", "Phiếu sửa nào trễ hẹn", late_jobs, "service_tickets", "/repairs"),
    Question("service", "Bao nhiêu phiếu sửa", service, "service_tickets", "/metrics", timed=True),
    Question("warranty", "Khách nào sắp hết bảo hành", warranty, "equipment", "/repairs"),
    Question("late_work", "Việc nào đang quá hạn", late_work, None, "/cases"),
    Question("stock_value", "Tồn kho trị giá bao nhiêu", stock_value, "inventory", "/restock", web_only=True),
    Question("profit", "Lãi bao nhiêu", profit, "pl_months", "/profit", timed=True, web_only=True),
)}
FIRST = ("debt_top", "revenue", "cash_in", "restock", "repair_quotes", "quiet_customers", "late_work")

# In order: the first rule whose words are all in the question wins, so the narrower ones come first.
RULES = (
    ("payables", (r"NO|phai tra|cong NO", r"nha cung cap|ncc|nha phan phoi|nha buon")),
    ("payables", (r"MINH (?:dang |con )?NO|minh (?:dang |con )?NO ai|phai tra ai",)),
    ("debt", (r"NO",)),
    ("profit", (r"LAI|loi nhuan|lai lo|lai rong|lai gop|co lai khong|lai bao nhieu|tien lai|LAI lo",)),
    ("warranty", (r"bao hanh", r"het|sap|den han")),
    ("repair_quotes", (r"bao gia", r"sua|may")),
    ("machines_ready", (r"may|sua xong", r"chua (?:den )?lay|cho (?:khach )?(?:lay|tra)|chua tra|bo quen|khong lay")),
    ("late_jobs", (r"phieu|sua|tho", r"tre|tre hen|qua hen|qua han")),
    ("late_work", (r"viec", r"tre|qua han|ton dong|chua lam|chua xong")),
    ("quiet_customers", (r"khach", r"(?:lau|chua|khong|ngung|ngung han) (?:\w+ )?(?:mua|quay lai|dat hang)|bo di|mat khach")),
    ("slow_stock", (r"hang|ton|kho|ma", r"ton lau|ton dong|lau khong ban|khong ban duoc|ban cham|cham ban|khong ai mua|nam kho|e")),
    ("restock", (r"(?:can|nen|phai|sap) (?:\w+ )?(?:nhap|mua them|dat them)|nhap (?:hang|gi|them|muc|may)|(?:sap |da )?het hang|sap het|dat hang gi",)),
    ("top_products", (r"hang|muc|may|san pham|ma|cai gi|gi", r"ban chay|ban (?:duoc )?nhieu|chay nhat")),
    ("top_customers", (r"khach|ai", r"mua (?:hang )?nhieu|lon nhat|nhieu tien nhat|vip|chi nhieu|top")),
    ("stock_value", (r"ton kho|kho hang|gia tri kho|hang ton", r"bao nhieu|gia tri|tri gia|the nao")),
    ("cash_in", (r"da thu|(?<!doanh )thu (?:duoc|ve|tien|bao nhieu)|tien (?:ve|thu)",)),
    ("revenue", (r"doanh thu|doanh so|ban (?:duoc|bao nhieu)|(?:bao nhieu|may) don|don hang",)),
    ("service", (r"phieu|sua may|dich vu", r"bao nhieu|may|the nao")),
)


def match(question, today):
    """(catalogue key or None, Period or None, customer_name or None)."""
    s = words(question)
    when, rest = period(s, today)
    for key, needs in RULES:
        if not all(_has(rest, n) for n in needs):
            continue
        if key != "debt":
            return key, when, None
        name = customer_name(question)
        if name:
            return "debt_customer", when, name
        return ("debt_overdue" if _has(rest, r"qua han|tre|lau|den han") else "debt_top"), when, None
    return None, when, None


def suggestions(question, web=True):
    """Catalogue titles, those sharing words with the question first. Each title is itself understood."""
    asked = set(words(question).split()) - {"nao", "bao", "nhieu", "khach", "nhat"}
    usable = [q for q in CATALOGUE.values() if q.key != "debt_customer" and (web or not q.web_only)]
    near = sorted((q for q in usable if asked & set(words(q.title).split())),
                  key=lambda q: -len(asked & set(words(q.title).split())))
    first = [CATALOGUE[k] for k in FIRST]
    return [q.title for q in dict.fromkeys([*near[:3], *first])][:7]


def _source(conn, entity):
    """(connected, the oldest last read of the live sources of this kind)."""
    row = conn.execute(text("""SELECT count(*) AS n, CASE WHEN bool_or(last_synced_at IS NULL) THEN NULL ELSE min(last_synced_at) END AS at
      FROM data_sources WHERE entity = :e AND deleted_at IS NULL AND status IN ('active', 'failed')"""), {"e": entity}).mappings().one()
    return row["n"] > 0, row["at"]


def answer(conn, question, *, web=True, now=None):
    """The answer to one question, in a read-only tenant snapshot (biz_metrics.snapshot_transaction). web=False: the app
    endpoint, without profit and cost of goods."""
    conn.execute(text("SET LOCAL transaction_read_only = on"))
    conn.execute(text(f"SET LOCAL statement_timeout = '{biz_metrics.STATEMENT_TIMEOUT}'"))
    now = now or datetime.now(UTC)
    tz = biz_metrics._timezone(conn)
    today = kpis.today_in(tz)
    key, when, name = match(question, today)
    out = {"understood": key is not None, "key": key, "title": None, "period": None, "lines": [], "rows": [], "more": 0,
           "href": None, "as_of": None, "stale": False, "note": None, "suggestions": []}
    if key is None:
        return out | {"suggestions": suggestions(question, web)}
    q = CATALOGUE[key]
    out |= {"title": f"“{name[1]}” đang nợ bao nhiêu" if name else q.title, "href": q.href}
    if q.web_only and not web:
        return out | {"note": "Lãi và giá vốn chỉ xem trên web ONE, không trả lời qua Zalo."}
    if q.timed:
        when = when or _month(today.replace(day=1), today, "tháng này")
        out["period"] = f"{when.label} ({_span(when.start, when.end)})"
    elif when is not None:
        out["note"] = "Số tính đến lúc này, không chia theo thời gian anh/chị hỏi."
    if q.entity:
        connected, at = _source(conn, q.entity)
        if not connected:
            return out | {"href": "/sources", "note": "Chưa kết nối nguồn dữ liệu cho câu này nên ONE chưa trả lời được."}
        out |= {"as_of": at.astimezone(ZoneInfo(tz)).isoformat() if at else None, "stale": at is None or at < now - STALE}
    lines, rows = q.answer(conn, {"tz": tz, "now": now, "period": when, "name": name, "costs": web})
    return out | {"lines": lines, "rows": rows[:TOP], "more": max(0, len(rows) - TOP)}


def zalo_text(a):
    """One plain message for Zalo, the figures exactly as computed."""
    if not a["understood"]:
        return "\n".join(["ONE chưa hiểu câu này. Hỏi thử:", *[f"· {s}" for s in a["suggestions"]]])
    out = [f"{a['title']}{', ' + a['period'] if a['period'] else ''}", *a["lines"]]
    out += [f"{i}. {r['name']}: {r['value']}" for i, r in enumerate(a["rows"], 1)]
    if a["more"]:
        out.append(f"… và {a['more']} dòng nữa, xem trên ONE.")
    if a["note"]:
        out.append(a["note"])
    if a["as_of"]:
        out.append(f"Số lấy lúc {datetime.fromisoformat(a['as_of']):%H:%M %d/%m}" + (", đã cũ hơn 24 giờ." if a["stale"] else "."))
    elif a["stale"]:
        out.append("Nguồn dữ liệu chưa đọc lần nào, số có thể thiếu.")
    return "\n".join(out)[:1900]

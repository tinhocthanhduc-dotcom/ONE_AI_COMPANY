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


_DATE = re.compile(r"(?:\bng[àa]y\s+)?(?<![\w/])(\d{1,2})/(\d{1,2})(?:/(\d{4}|\d{2}))?(?![\w/])", re.IGNORECASE)


def _dates(value):
    """20/12, 20/12/2026 and "ngày 20/12/26" → "ngày 20 tháng 12 năm 2026"."""
    def spelled(m):
        year = m.group(3)
        return f"ngày {m.group(1)} tháng {m.group(2)}" + (f" năm {year if len(year) == 4 else '20' + year}" if year else "")
    return _DATE.sub(spelled, value)


_TIME = {"ngay": "ngày", "tuan": "tuần", "thang": "tháng", "quy": "quý", "nam": "năm", "hom": "hôm"}


def _tokens(question):
    """(as typed in lower case, without accents), word by word. "nợ", "lãi", "mình", "thứ", "tối" and "mấy" become NO, LAI,
    MINH, THU, TOI and MAY: without accents they are also "nó", "lại", a customer called Minh, "thu", "tôi" and "máy". NO
    also counts in a question with no accents at all."""
    typed = re.findall(r"[^\W_]+", unicodedata.normalize("NFC", str(question or "")).lower())
    bare = all(_plain(w) == w for w in typed)
    raw = re.findall(r"[^\W_]+", _dates(unicodedata.normalize("NFC", str(question or ""))).lower())
    marked = {"nợ": "NO", "lãi": "LAI", "mình": "MINH", "thứ": "THU", "tối": "TOI", "mấy": "MAY"} | ({"no": "NO"} if bare else {})
    # "Tuấn", "thắng" or "quỹ" is not a time: in capitals, so that no time word matches it.
    for w in raw:
        if _plain(w) in _TIME and _plain(w) != w != _TIME[_plain(w)]:
            marked[w] = _plain(w).upper()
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


_COUNTS = {"mot": 1, "hai": 2, "ba": 3, "bon": 4, "nam": 5, "sau": 6, "bay": 7, "tam": 8, "chin": 9, "muoi": 10}
_YEAR = r"(?: nam (?:20\d\d|nay|ngoai|truoc)| 20\d\d)?"
_DAY = rf"ngay \d{{1,2}} thang \d{{1,2}}{_YEAR}"
_LAST = r"(?:qua|gan day|gan nhat|vua roi|vua qua|nay|tro lai day)"
PERIOD = "|".join((
    rf"tu {_DAY} (?:den|toi) {_DAY}", _DAY, r"ngay \d{1,2}(?! (?:thang|den|toi))", r"hom nay|hom qua|hom kia",
    rf"(?:\d{{1,3}}|{'|'.join(_COUNTS)}) (?:ngay|tuan|thang|nam) {_LAST}",
    r"(?:tu )?dau (?:tuan|thang|quy|nam)(?: nay)? (?:den|toi) (?:hom nay|nay|gio|hien tai)", r"tu dau (?:tuan|thang|quy|nam)(?: nay)?",
    r"(?:tuan|thang|quy|nam) (?:nay|truoc|roi|qua|vua roi|vua qua)", "nam ngoai",
    rf"(?:thang |t)\d{{1,2}}{_YEAR}", rf"(?:quy |q)[1-4]{_YEAR}", r"nam 20\d\d", r"trong (?:ngay|tuan|thang|quy|nam)$"))
_COMPARED = {"hom nay": "hom qua", "tuan nay": "tuan truoc", "thang nay": "thang truoc"}
# A word before or after the period that changes it ("cuối tháng trước", "từ tháng 9", "mấy tháng qua", "tháng 9 đến ..."),
_CHANGED_BEFORE = re.compile(r"(?:^| )(?:dau|cuoi|giua|tu|den|truoc|sau|ngoai|MAY|vai|cac|tung|sang|trua|chieu|TOI|dem|(?<!top )(?<!\d)\d+|"
                             + "|".join(_COUNTS) + r") (?:trong )?$")
_CHANGED_AFTER = re.compile(r"^ (?:den|tro|toi) (?:nay|di|ve|\d+|thang|quy|nam|ngay|cuoi)\b")
# and time words ONE did not read.
UNREAD = (r"ngay|tuan|thang|quy|nam|hom|THU (?:hai|ba|tu|nam|sau|bay|\d)|chu nhat|tet|dip|\d+ (?:gio|tieng)|t\d{1,2}|q\d|"
          r"(?:sang|trua|chieu|toi|TOI|dem) (?:nay|qua|mai)|20\d\d")
PERIODS_KNOWN = ("hôm nay, hôm qua, ngày 20/12, tuần này, tuần trước, tháng này, tháng trước, tháng 11, quý này, quý 3, "
                 "năm nay, năm ngoái, 7 ngày qua, 3 tháng qua, từ ngày 1/12 đến ngày 15/12")


def _shift(day, months):
    """The same day some months earlier, or the last day of that shorter month."""
    n = day.year * 12 + day.month - 1 - months
    first = date(n // 12, n % 12 + 1, 1)
    return min(first + timedelta(days=day.day - 1), _end(first))


def _end(first):
    return date(first.year + (first.month == 12), first.month % 12 + 1, 1) - timedelta(days=1)


def _quarter(first, today, label):
    before = _shift(first, 3)
    end = _end(_shift(first, -2))
    return Period(first, min(end, today), label, (before, first - timedelta(days=1)) if end <= today else None)


def _year(year, today, label):
    first = date(year, 1, 1)
    whole = (date(year - 1, 1, 1), date(year - 1, 12, 31)) if year < today.year else None
    return Period(first, min(date(year, 12, 31), today), label, whole)


def _asked_year(p, today):
    """The year named in p, or None."""
    if re.search(r"nam (?:ngoai|truoc)$", p):
        return today.year - 1
    if p.endswith("nam nay"):
        return today.year
    m = re.search(r"\b20\d\d$", p)
    return int(m.group()) if m else None


def _one_day(p, today):
    day, month = (int(n) for n in re.findall(r"\d+", p)[:2])
    year = _asked_year(p, today)
    try:
        found = date(year or today.year, month, day)
        return date(today.year - 1, month, day) if year is None and found > today else found
    except ValueError:
        return None


def _read(p, today):
    """The Period of one matched expression, or None when there is no such time or it is still to come."""
    monday = today - timedelta(days=today.weekday())
    month = today.replace(day=1)
    quarter = date(today.year, (today.month - 1) // 3 * 3 + 1, 1)
    days = re.findall(_DAY, p)
    if len(days) == 2:
        a, b = (_one_day(d, today) for d in days)
        if a and b and a > b and _asked_year(days[0], today) is None:
            a = _one_day(f"{days[0]} {b.year}", today)
        return _days(a, b, "khoảng ngày") if a and b and a <= b <= today else None
    if days or re.fullmatch(r"ngay \d+", p):
        if days:
            day = _one_day(p, today)
        else:
            n = int(p.split()[1])
            day = next((f + timedelta(days=n - 1) for f in (month, _shift(month, 1))
                        if 1 <= n <= _end(f).day and f + timedelta(days=n - 1) <= today), None)
        return _days(day, day, f"ngày {day.day}/{day.month}/{day.year}") if day and day <= today else None
    if p.startswith("hom"):
        n = ("hom nay", "hom qua", "hom kia").index(p)
        return _days(today - timedelta(days=n), today - timedelta(days=n), ("hôm nay", "hôm qua", "hôm kia")[n])
    m = re.match(rf"(\d+|{'|'.join(_COUNTS)}) (ngay|tuan|thang|nam) {_LAST}$", p)
    if m and not p.startswith("nam nam"):
        n = _COUNTS.get(m.group(1)) or int(m.group(1))
        unit = m.group(2)
        if not 1 <= n <= {"ngay": 366, "tuan": 52, "thang": 24, "nam": 3}[unit]:
            return None
        label = f"{n} {_TIME[unit]} qua"
        if unit in ("ngay", "tuan"):
            return _days(today - timedelta(days=n * (7 if unit == "tuan" else 1) - 1), today, label)
        return _days(_shift(today, n * (12 if unit == "nam" else 1)) + timedelta(days=1), today, label)
    year = _asked_year(p, today)
    numbers = re.match(r"(?:thang |t|quy |q)(\d+)", p)
    if numbers:
        n, quarterly = int(numbers.group(1)), p.startswith("q")
        if not 1 <= n <= 12:
            return None
        n = n * 3 - 2 if quarterly else n
        first = date(year or (today.year if n <= today.month else today.year - 1), n, 1)
        if first > today:
            return None
        return _quarter(first, today, f"quý {(n + 2) // 3}/{first.year}") if quarterly else _month(first, today)
    if year is not None and p.startswith("nam"):
        label = {today.year: "năm nay", today.year - 1: "năm ngoái"}.get(year, f"năm {year}")
        return _year(year, today, label) if year <= today.year else None
    unit = re.search(r"tuan|thang|quy|nam|ngay", p).group()
    last = re.search(r"(?:truoc|roi|qua)$", p) is not None and "dau" not in p
    if unit == "ngay":
        return _days(today, today, "hôm nay")
    if unit == "tuan":
        if last:
            return _days(monday - timedelta(days=7), monday - timedelta(days=1), "tuần trước")
        return Period(monday, today, "tuần này", (monday - timedelta(days=7), today - timedelta(days=7)))
    if unit == "thang":
        return _month(_shift(month, 1), today, "tháng trước") if last else _month(month, today, "tháng này")
    if unit == "quy":
        return _quarter(_shift(quarter, 3), today, "quý trước") if last else Period(quarter, today, "quý này")
    return _year(today.year - 1, today, "năm ngoái") if last else _year(today.year, today, "năm nay")


def period(s, today):
    """(Period or None, the question without those words). A time that ONE does not read exactly stays in the question,
    where unread_time() finds it."""
    m = re.search(rf"\b(?:trong )?({PERIOD})(?!\S)", s)
    before = re.sub(r"\d+ $", "", s[:m.start()]) if m and m.group(1).startswith("hom") else s[:m.start()] if m else ""  # "Quận 7 hôm nay"
    if m is None or _CHANGED_BEFORE.search(before) or _CHANGED_AFTER.search(s[m.end():]):
        return None, s
    found = _read(m.group(1), today)
    if found is None:
        return None, s
    after = s[m.end():]
    other = _COMPARED.get(m.group(1))
    if other:  # "tháng này so với tháng trước": the answer compares with it anyway
        after = re.sub(rf"^ so voi {other}\b", "", after)
    return found, (s[:m.start()] + " " + after).strip()


def unread_time(rest):
    return _has(rest, UNREAD)


# Words around a name in a debt question; what is left between them is the customer's name. Compared with their accents
# when the question has any ("hàng" is not "Hằng", "chỉ" is not "Chi").
_FILLER = frozenset(re.findall(r"\w+", """ai anh ấy bạn báo bằng bên bị cả các cái cần cho chủ chú chưa có cô còn công cty cũ của
cũng cuối cứ đang đã đến để đi đó em gì giờ giúp hãy hay hiện hỏi khách khoản không là lại lâu lúc mà mình mỗi một nào này nay
nhà nhé nhỉ những ở ơi phải qua quá rồi sao số tại tất tiền tới tôi tổng trả tra trễ trong và vậy về với xem à ạ bác chị ông bà
hàng hạn hết hơn nhất nhiều nhiêu ít đơn vị biết từ thì"""))
# Not a name either, but a condition ONE does not apply: it is said back (left_out), never taken for a customer.
_CONDITION = frozenset((
    "được", "hẹn", "mới", "trên", "dưới", "khoảng", "triệu", "tỷ", "tỉ", "nghìn", "ngàn", "trăm", "sắp", "chậm", "lớn",
    "nhỏ", "đòi", "nhắc", "thanh", "toán", "mấy"))
_CONDITION_BARE = frozenset(_plain(w) for w in _CONDITION)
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
        if bare:
            return plain[i].lower() in _FILLER_BARE | _CONDITION_BARE
        return raw[i] in _FILLER or raw[i] in _CONDITION
    best = []
    for indexes in parts:
        while indexes and filler(indexes[0]):
            indexes.pop(0)
        while indexes and filler(indexes[-1]):
            indexes.pop()
        if all(raw[i].isdigit() for i in indexes) and any(w in (_CONDITION_BARE if bare else _CONDITION) for w in raw):
            continue  # "trên 10 triệu"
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
    return f"{a:%d/%m/%Y}" if a == b else f"{a:%d/%m}–{b:%d/%m/%Y}" if a.year == b.year else f"{a:%d/%m/%Y}–{b:%d/%m/%Y}"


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
    """From the sales software's own profit and loss table, which is by month: the months the period touches."""
    first, last = x["period"].start.replace(day=1), x["period"].end.replace(day=1)
    found = app_pl.months(conn, first, last)
    if not found:
        return ["Phần mềm bán hàng chưa gửi bảng lãi lỗ của kỳ này cho ONE."], []
    keys = sorted(found)
    span = " đến ".join(f"tháng {int(k[5:])}/{k[:4]}" for k in dict.fromkeys((keys[0], keys[-1])))
    rows = [{"name": name, "value": _vnd(sum(m[key] for m in found.values()))} for key, name in
            (("revenue_minor", "Doanh thu"), ("cost_minor", "Giá vốn"), ("gross_minor", "Lãi gộp"), ("payroll_minor", "Lương"),
             ("expenses_minor", "Chi phí"), ("other_minor", "Khoản khác")) if all(m[key] is not None for m in found.values())]
    net = sum(m["net_minor"] for m in found.values())
    out = [f"{'Lãi' if net >= 0 else 'Lỗ'} ròng {span}: {_vnd(abs(net))}, theo bảng lãi lỗ của phần mềm bán hàng."]
    wanted = (last.year - first.year) * 12 + last.month - first.month + 1
    if len(found) < wanted:
        out.append(f"Mới có số của {len(found)}/{wanted} tháng trong kỳ này.")
    whole = x["period"].start == first and x["period"].end in (_end(last), x["today"])
    if not whole:
        out.append("Lãi lỗ chỉ tính theo tháng, không tách được theo ngày anh/chị hỏi.")
    return out, rows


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
    part: str | None = None  # rows read along with that source (sync.EXTRA), with their own time of last read
    also: tuple = ()  # other sources and parts the figures use when the business has them


CATALOGUE = {q.key: q for q in (
    Question("debt_top", "Khách nào đang nợ nhiều nhất", debt_top, "receivables", "/metrics"),
    Question("debt_overdue", "Khách nào nợ quá hạn", debt_overdue, "receivables", "/metrics"),
    Question("debt_customer", "Một khách đang nợ bao nhiêu", debt_customer, "receivables", "/metrics"),
    Question("revenue", "Doanh thu bao nhiêu", revenue, "orders", "/metrics", timed=True),
    Question("cash_in", "Đã thu bao nhiêu tiền", cash_in, "receipts", "/metrics", timed=True),
    Question("top_products", "Hàng nào bán chạy nhất", top_products, "order_lines", "/metrics", timed=True),
    Question("top_customers", "Khách nào mua nhiều nhất", top_customers, "orders", "/metrics", timed=True),
    Question("quiet_customers", "Khách nào lâu không mua lại", quiet_customers, "orders", "/repurchase"),
    Question("restock", "Cần nhập hàng gì", restock, "inventory", "/restock",
             also=("orders", "purchases")),
    Question("slow_stock", "Hàng nào tồn lâu không bán", slow_stock, "inventory", "/restock",
             also=("orders", "service_tickets")),
    Question("payables", "Mình đang nợ nhà cung cấp bao nhiêu", payables, "inventory", "/restock", part="payables"),
    Question("repair_quotes", "Báo giá sửa nào khách chưa trả lời", repair_quotes, "service_tickets", "/repairs", part="jobs"),
    Question("machines_ready", "Máy nào sửa xong khách chưa lấy", machines_ready, "service_tickets", "/repairs", part="jobs"),
    Question("late_jobs", "Phiếu sửa nào trễ hẹn", late_jobs, "service_tickets", "/repairs", part="jobs"),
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
    ("slow_stock", (r"hang|ton|kho|ma", r"ton lau|ton dong|lau khong ban|khong ban duoc|ban cham|cham ban|khong ai mua|[nN][aA][mM] kho|e")),
    ("restock", (r"(?:can|nen|phai|sap) (?:\w+ )?(?:nhap|mua them|dat them)|nhap (?:hang|gi|them|muc|may)|(?:sap |da )?het hang|sap het|dat hang gi",)),
    ("top_products", (r"hang|muc|may|san pham|ma|cai gi|gi", r"ban chay|ban (?:duoc )?nhieu|chay nhat")),
    ("top_customers", (r"khach|ai", r"mua (?:hang )?nhieu|lon nhat|nhieu tien nhat|vip|chi nhieu|top")),
    ("stock_value", (r"ton kho|kho hang|gia tri kho|hang ton", r"bao nhieu|gia tri|tri gia|the nao")),
    ("cash_in", (r"da thu|(?<!doanh )thu (?:duoc|ve|tien|bao nhieu)|tien (?:ve|thu)",)),
    ("revenue", (r"doanh thu|doanh so|ban (?:duoc|bao nhieu)|(?:bao nhieu|may|MAY) don|don hang",)),
    ("service", (r"phieu|sua may|dich vu", r"bao nhieu|may|MAY|the nao")),
)


# Orders or money that the sales figures do not single out: no answer rather than the figure of all orders.
_OTHER_FIGURE = {"revenue": r"chua|huy|tra lai|tra hang|hoan|giao|cho|ngay nao|thang nao", "cash_in": r"chua thu|chua ve"}


def _understand(question, today):
    """(catalogue key or None, Period or None, customer_name or None, the question without the words of its period)."""
    when, rest = period(words(question), today)
    for key, needs in RULES:
        if not all(_has(rest, n) for n in needs):
            continue
        if key in _OTHER_FIGURE and _has(rest, _OTHER_FIGURE[key]):
            return None, when, None, rest
        if key != "debt":
            return key, when, None, rest
        name = customer_name(question)
        if name:
            return "debt_customer", when, name, rest
        return ("debt_overdue" if _has(rest, r"qua han|tre|lau|den han") else "debt_top"), when, None, rest
    return None, when, None, rest


def match(question, today):
    """(catalogue key or None, Period or None, customer_name or None)."""
    return _understand(question, today)[:3]


# Words that ask for a figure without narrowing it, besides _FILLER and the words of the entry itself.
_NEUTRAL = frozenset((
    "bao", "ty", "ti", "tnhh", "kho", "khá", "tốt",
    "doanh", "thu", "số", "bán", "được", "cửa", "tiệm", "shop", "chung", "như", "thế", "ra", "liệt", "kê", "danh",
    "sách", "top", "cộng", "kinh", "tình", "hình", "kết", "quả", "thực", "tế", "gần", "đây", "ta", "tăng", "giảm",
    "so", "kỳ", "với", "mấy", "đầu", "tính", "xin", "thống", "báo", "cáo", "nhiêu", "trị", "giá", "lúc", "bọn",
    "chúng", "tụi", "nhỉ", "hông", "hem", "ko", "k", "dc", "đc", "đạt", "làm", "ăn", "lời", "lãi", "lỗ", "lợi",
    "nhuận", "tồn", "mua", "mặt", "sản", "phẩm", "máy", "mực", "món", "loại", "mã", "chạy", "sửa", "phiếu", "dịch",
    "vụ", "xong", "chưa", "trả", "lấy", "hẹn", "thời", "gian", "việc", "nhập", "thêm", "sắp", "lâu", "ngừng", "quay",
    "bỏ", "mất", "người", "hay", "kèm", "giùm", "dùm", "thử", "chậm", "nợ", "công", "thu", "về", "đồng", "vnd", "vnđ",
    "nhận", "mở", "nên", "phải", "đặt"))


def left_out(question, key, today):
    """Words of the question that narrow it in a way the entry does not apply ("doanh thu của công ty Minh An"), as typed."""
    raw, plain, bare = _tokens(question)
    when = re.search(rf"\b(?:trong )?({PERIOD})(?!\S)", " ".join(plain)) if period(" ".join(plain), today)[0] else None
    known = _FILLER | _NEUTRAL | frozenset(re.findall(r"\w+", CATALOGUE[key].title.lower()))
    known = {_plain(w) for w in known} if bare else known
    out, at = [], 0
    for i, w in enumerate(plain):
        in_period = when is not None and when.start() <= at < when.end()
        at += len(w) + 1
        if in_period or raw[i] in known or w.lower() in known or (raw[i].isdigit() and i and plain[i - 1] == "top"):
            continue
        out.append(raw[i])
    return " ".join(out)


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


def _read_at(conn, q):
    """(connected, the part was ever read, when the oldest figures of this answer were read)."""
    connected, at = _source(conn, q.entity)
    times = [at]
    if q.part:
        times = [biz_metrics.part_read_at(conn, q.part)]
        if times == [None]:
            return connected, False, None
    for name in q.also:
        if name in biz_metrics.PARTS:
            at = biz_metrics.part_read_at(conn, name)
            times += [at] if at else []
        else:
            other, at = _source(conn, name)
            times += [at] if other else []
    return connected, True, None if None in times else min(times)


def answer(conn, question, *, web=True, now=None):
    """The answer to one question, in a read-only tenant snapshot (biz_metrics.snapshot_transaction). web=False: the app
    endpoint, without profit and cost of goods."""
    conn.execute(text("SET LOCAL transaction_read_only = on"))
    conn.execute(text(f"SET LOCAL statement_timeout = '{biz_metrics.STATEMENT_TIMEOUT}'"))
    now = now or datetime.now(UTC)
    tz = biz_metrics._timezone(conn)
    today = kpis.today_in(tz)
    key, when, name, rest = _understand(question, today)
    out = {"understood": key is not None, "key": key, "title": None, "period": None, "lines": [], "rows": [], "more": 0,
           "href": None, "as_of": None, "stale": False, "note": None, "suggestions": []}
    if key is None:
        return out | {"suggestions": suggestions(question, web)}
    q = CATALOGUE[key]
    out |= {"title": f"“{name[1]}” đang nợ bao nhiêu" if name else q.title, "href": q.href}
    if q.web_only and not web:
        return out | {"note": "Lãi và giá vốn chỉ xem trên web ONE, không trả lời qua Zalo."}
    if q.timed:
        if unread_time(rest):
            return out | {"note": f"ONE chưa đọc được mốc thời gian trong câu hỏi nên chưa đưa số. ONE hiểu: {PERIODS_KNOWN}."}
        when = when or _month(today.replace(day=1), today, "tháng này")
        out["period"] = f"{when.label} ({_span(when.start, when.end)})"
    elif when is not None or (unread_time(rest) and not name):
        out["note"] = "Số tính đến lúc này, không chia theo thời gian anh/chị hỏi."
    if q.entity:
        connected, ever, at = _read_at(conn, q)
        if not connected:
            return out | {"href": "/sources", "note": "Chưa kết nối nguồn dữ liệu cho câu này nên ONE chưa trả lời được."}
        if not ever:
            return out | {"href": "/sources", "note": "ONE chưa đọc được phần này từ phần mềm bán hàng nên chưa trả lời được. "
                          "Phần mềm cần bản mới hoặc khóa có quyền đọc phần này."}
        out |= {"as_of": at.astimezone(ZoneInfo(tz)).isoformat() if at else None, "stale": at is None or at < now - STALE}
    lines, rows = q.answer(conn, {"tz": tz, "now": now, "today": today, "period": when, "name": name, "costs": web})
    ignored = "" if name else left_out(question, key, today)
    if ignored:
        lines = [f"ONE chưa lọc được theo “{support.mask(ignored)[0][:80]}”. Số dưới đây tính chung tất cả.", *lines]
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

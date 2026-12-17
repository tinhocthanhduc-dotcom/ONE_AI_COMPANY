"""ONE-166: order files exported from Shopee Seller Center and TikTok Shop Seller Center.

A shop that sells only on marketplaces has no sales software: its data is the order export of each marketplace.
The owner uploads that file as it comes (no column mapping to fill in). The file has one row per product line, with
the order fields repeated on every line; this module groups the rows into orders that carry their lines, plus the
products (by SKU) and buyers seen on them.

Headers are matched after normalization (lower case, no accents, letters and digits only), in Vietnamese and in
English, because each Seller Center exports in the language of its interface. Buyers are kept only as a keyed hash
of the marketplace username (one per organization and platform): the marketplace hides phone numbers and addresses,
and ONE stores none (ADR-0003 point 1). The hash is enough to see who buys again.
"""
import hashlib
import hmac
import math
import re
import unicodedata
from datetime import datetime

import consents

TEMPLATES = {"shopee_orders": "Shopee", "tiktok_orders": "TikTok Shop"}
PLATFORM = {"shopee_orders": "shopee", "tiktok_orders": "tiktok_shop"}

# canonical key -> header names as exported (Vietnamese and English Seller Center); the first present one wins.
ALIASES = {
    "order_id": ("Mã đơn hàng", "Order ID", "ID đơn hàng", "Order SN"),
    "ordered_at": ("Ngày đặt hàng", "Created Time", "Thời gian tạo", "Thời gian tạo đơn hàng", "Thời gian đặt hàng"),
    "status": ("Trạng Thái Đơn Hàng", "Order Status", "Trạng thái đơn hàng"),
    "return_type": ("Cancelation/Return Type", "Cancellation/Return Type", "Loại yêu cầu hủy/trả hàng",
                    "Trạng thái Trả hàng/Hoàn tiền"),
    "sku": ("SKU phân loại hàng", "Seller SKU", "SKU người bán", "SKU sản phẩm", "SKU ID", "ID SKU"),
    "name": ("Tên sản phẩm", "Product Name"),
    "variation": ("Tên phân loại hàng", "Variation", "Biến thể", "Phân loại"),
    "quantity": ("Số lượng", "Quantity"),
    "returned": ("Returned quantity", "Sku Quantity of return", "Số lượng trả hàng"),
    # Shopee leaves "Giá ưu đãi" empty and gives the list price and the seller's discount of the line instead.
    "list_price": ("Giá gốc",),
    "seller_discount": ("Tổng số tiền được người bán trợ giá",),
    # Order-level voucher paid by the shop (Shopee repeats it on every line of the order); platform vouchers are
    # paid by the marketplace and stay in the shop's revenue.
    "shop_voucher": ("Mã giảm giá của Shop",),
    # TikTok's "SKU Subtotal After Discount" also takes off the platform's discount, which TikTok pays the shop.
    "platform_discount": ("SKU Platform Discount",),
    "unit_price": ("Giá ưu đãi", "SKU Unit Original Price", "Giá gốc đơn vị SKU", "Giá gốc"),
    "line_total": ("Tổng giá bán (sản phẩm)", "SKU Subtotal After Discount", "Tổng phụ SKU sau chiết khấu",
                   "Tổng phụ của SKU sau chiết khấu"),
    "order_total": ("Tổng giá trị đơn hàng (VND)", "Order Amount", "Số tiền đơn hàng", "Tổng số tiền đơn hàng"),
    "buyer": ("Người Mua", "Buyer Username", "Tên người dùng của người mua", "Tên người dùng người mua"),
    "province": ("Tỉnh/Thành phố", "Province", "Tỉnh/thành phố"),
    # ONE-167: the recipient as the export shows it (the marketplace masks most phones). Sealed by sync.py, never
    # given to a model; only the shop owner opens it, one order at a time.
    "recipient_name": ("Tên Người nhận", "Recipient", "Tên người nhận", "Người nhận"),
    "recipient_phone": ("Số điện thoại", "Phone #", "Số điện thoại người nhận"),
    "address": ("Địa chỉ nhận hàng", "Detail Address", "Địa chỉ chi tiết", "Additional address information",
                "Street Name", "Địa chỉ"),
    "ward": ("Villages", "Phường/Xã", "Phường", "City/Ward"),
    "district": ("TP / Quận / Huyện", "Quận", "Districts", "Quận/Huyện", "County"),
}
# ONE-171: marketplace fees listed on each order of the export (Shopee repeats them on every line: read once per
# order). They are the marketplace's estimate until the income / settlement file says what was paid out.
FEE_PARTS = {"fixed": ("Phí cố định",), "service": ("Phí Dịch Vụ",), "payment": ("Phí xử lý giao dịch", "Phí thanh toán")}
for _part, _names in FEE_PARTS.items():
    ALIASES[f"fee_{_part}"] = _names
RECIPIENT_LIMITS = {"name": 100, "phone": 30, "address": 500}
REQUIRED = ("order_id", "ordered_at", "quantity")
# A real order id: letters and digits only. TikTok puts a line of column descriptions under the header row
# ("Platform unique order ID."), which this skips without counting it as a bad row.
ORDER_ID = re.compile(r"[A-Za-z0-9]{6,40}")
CANCELLED_WORDS = ("huy", "cancel")
RETURNED_WORDS = ("tra hang", "hoan tien", "return", "refund")
COMPLETED_WORDS = ("hoan thanh", "hoan tat", "completed", "da giao", "delivered", "giao thanh cong",
                   "nhan duoc hang")
# A return / refund column that only says the request was turned down (or the return was cancelled) is not a return.
NOT_RETURNED_WORDS = ("tu choi", "reject", "huy", "cancel")
# The return / refund column counts only when it names a request: Shopee "Đã Chấp Thuận Yêu Cầu", TikTok
# "Return/Refund". Any other word there ("Không", "-") is not a return.
RETURN_REQUEST_WORDS = RETURNED_WORDS + ("chap thuan", "approved", "yeu cau", "request", "dang xu ly", "processing")
MAX_ORDERS = 50_000


class TemplateMismatch(Exception):
    """The file is not an order export of this marketplace (a required column is missing)."""


def norm(header):
    """'Trạng Thái Đơn Hàng' -> 'trangthaidonhang'; 'Tổng giá trị đơn hàng (VND)' -> 'tonggiatridonhangvnd'."""
    value = unicodedata.normalize("NFD", str(header or "")).replace("đ", "d").replace("Đ", "d")
    value = "".join(ch for ch in value if unicodedata.category(ch) != "Mn").lower()
    return re.sub(r"[^a-z0-9]", "", value)


def _words(value):
    value = unicodedata.normalize("NFD", str(value or "")).replace("đ", "d").replace("Đ", "d")
    value = "".join(ch for ch in value if unicodedata.category(ch) != "Mn").lower()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", value).split())


def columns(headers):
    """canonical key -> headers of the file for it, in alias order (a row takes the first non-empty one:
    Shopee leaves "SKU phân loại hàng" empty for a product without variations, "SKU sản phẩm" then holds the SKU)."""
    present = {norm(h): h for h in headers if isinstance(h, str) and h}
    found = {}
    for key, names in ALIASES.items():
        hits = [present[norm(name)] for name in names if norm(name) in present]
        if hits:
            found[key] = list(dict.fromkeys(hits))
    return found


def money(value):
    """Whole đồng from 150000, 150000.0, '150.000', '150,000', 'VND 150,000', '₫150.000', '150000.00'; None if empty."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError("bad_number")  # noqa: TRY004 - the code is what the run records
    if isinstance(value, int):
        number = value
    elif isinstance(value, float):
        number = round(value)
    else:
        raw = re.sub(r"(?i)\s|vnd|đ|₫", "", str(value))
        if raw in ("", "-"):
            return None
        cents = re.fullmatch(r"(\d+(?:([.,])\d{3})*)[.,](\d{1,2})", raw)
        if cents and (cents.group(2) is None or cents.group(2) not in raw[cents.end(1):]):
            raw = cents.group(1)
        if not re.fullmatch(r"\d{1,3}(?:([.,])\d{3})(?:\1\d{3})*|\d+", raw):
            raise ValueError("bad_number")
        number = int(re.sub(r"[.,]", "", raw))
    if number < 0:
        raise ValueError("bad_number")
    return number


def quantity(value):
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError("bad_number")  # noqa: TRY004 - the code is what the run records
    if isinstance(value, int | float):
        number = value
    else:
        raw = str(value).strip().replace(",", ".")
        try:
            number = float(raw)
        except ValueError:
            raise ValueError("bad_number") from None
    if math.isnan(number) or number < 0 or number >= 1e9:
        raise ValueError("bad_number")
    return int(number) if float(number).is_integer() else number


SLASH_DATE = re.compile(r"\s*(\d{1,2})/(\d{1,2})/\d{4}")


def month_first(values, english):
    """Whether a/b/yyyy dates of one column are month first: a part above 12 or a 12-hour clock settles it, else the
    language of the headers (an English export is US month first, a Vietnamese one day first). Review #350 L2."""
    for value in values:
        m = SLASH_DATE.match(str(value or ""))
        if not m:
            continue
        if re.search(r"(?i)[ap]m\s*$", str(value)) or int(m.group(2)) > 12:
            return True
        if int(m.group(1)) > 12:
            return False
    return english


def timestamp(value, us=False):
    """'2026-12-01 10:23', '01/12/2026 10:23:45' (day first), '12/01/2026 10:23:45 AM' or us=True (month first) ->
    'YYYY-MM-DD HH:MM:SS' or a datetime as is."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value
    raw = " ".join(str(value).split())
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?", raw)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        hh, mm, ss = int(m.group(4) or 0), int(m.group(5) or 0), int(m.group(6) or 0)
    else:
        m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})(?: (\d{1,2}):(\d{2})(?::(\d{2}))?(?: ?([AaPp][Mm]))?)?", raw)
        if not m:
            raise ValueError("bad_date")
        a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        hh, mm, ss = int(m.group(4) or 0), int(m.group(5) or 0), int(m.group(6) or 0)
        ampm = (m.group(7) or "").lower()
        # A 12-hour clock or an English export means the US layout (month first); otherwise Vietnamese (day first).
        mo, d = (a, b) if ampm or us else (b, a)
        if mo > 12 and d <= 12:
            mo, d = d, mo
        if ampm == "pm" and hh < 12:
            hh += 12
        elif ampm == "am" and hh == 12:
            hh = 0
    try:
        return datetime(y, mo, d, hh, mm, ss).strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        raise ValueError("bad_date") from None


def status_of(status, return_type):
    """A canonical status: cancelled / returned / completed / open (biz_metrics counts cancelled and returned out)."""
    s, r = f" {_words(status)} ", f" {_words(return_type)} "

    def has(text_value, words):
        # Whole words only: "huy" (hủy) must not match "van chuyen" (vận chuyển).
        return any(re.search(rf"\b{w}", text_value) for w in words)

    if has(s, CANCELLED_WORDS):
        return "cancelled"
    # A live return / refund request (Shopee: "Đã Chấp Thuận Yêu Cầu", TikTok: "Return/Refund").
    if has(r, RETURN_REQUEST_WORDS) and not has(r, NOT_RETURNED_WORDS):
        return "returned"
    # Before the return words: Shopee's "Người mua xác nhận đã nhận được hàng, tuy nhiên ... Trả hàng/Hoàn tiền tới
    # ngày ..." is a delivered order that could still be returned, not a return.
    if has(s, COMPLETED_WORDS):
        return "completed"
    if has(s, RETURNED_WORDS):
        return "returned"
    return "open"


def buyer_id(username, org, platform, env=None):
    """Keyed hash of a marketplace username, per organization and platform; None without a name or a key."""
    name = " ".join(str(username or "").split()).lower()
    if not name or name in ("-", "*") or set(name) <= {"*"}:
        return None
    try:
        key = consents.hash_key(env)
    except consents.NotConfigured:
        return None
    return hmac.new(key, f"buyer:{org}:{platform}:{name}".encode(), hashlib.sha256).hexdigest()[:32]


def _text(value, limit):
    if value is None:
        return None
    text_value = " ".join(str(value).split())
    return text_value[:limit] or None


def recipient_of(cell, row):
    """{name, phone, address} of one export row, or None when the export has none of them."""
    name = _text(cell(row, "recipient_name"), RECIPIENT_LIMITS["name"])
    phone = _text(cell(row, "recipient_phone"), RECIPIENT_LIMITS["phone"])
    parts = []
    for key in ("address", "ward", "district", "province"):
        part = _text(cell(row, key), 200)
        # Shopee's "Địa chỉ nhận hàng" already ends with the district and province.
        if part and not any(_words(part) in _words(p) for p in parts):
            parts.append(part)
    address = ", ".join(parts)[:RECIPIENT_LIMITS["address"]] or None
    if not (name or phone or address):
        return None
    return {"name": name or "", "phone": phone or "", "address": address or ""}


def fees_of(cell, row):
    """{"parts": {part: minor}, "total": minor} when the file lists any fee column, else None."""
    parts = {}
    for part in FEE_PARTS:
        value = money(cell(row, f"fee_{part}"))
        if value is not None:
            parts[part] = max(round(value), 0)
    return {"parts": parts, "total": sum(parts.values())} if parts else None


def to_orders(rows, template, org, env=None):
    """Rows of the file ({header: value}) -> canonical order rows that carry 'lines', 'customer' and 'products'.
    Raises TemplateMismatch when a required column is missing; a bad row becomes {'_error': code}."""
    if template not in TEMPLATES:
        raise TemplateMismatch("unknown template")
    headers = []
    for row in rows[:5]:
        headers.extend(k for k in row if k not in headers)
    cols = columns(headers)
    if any(key not in cols for key in REQUIRED) or not ({"line_total", "order_total"} & set(cols)):
        raise TemplateMismatch("missing column")
    channel, platform = TEMPLATES[template], PLATFORM[template]
    english = norm(cols["ordered_at"][0]) == norm("Created Time")

    def cell(row, key):
        for header in cols.get(key, ()):
            value = row.get(header)
            if value is not None and str(value).strip() != "":
                return value
        return None

    us = month_first((cell(r, "ordered_at") for r in rows[:MAX_ORDERS]), english)
    orders, errors = {}, []
    for row in rows:
        raw_id = _text(cell(row, "order_id"), 60)
        if raw_id is None or not ORDER_ID.fullmatch(raw_id):
            # Blank lines, TikTok's description line and footers are not orders.
            continue
        try:
            ordered_at = timestamp(cell(row, "ordered_at"), us)
            qty = quantity(cell(row, "quantity")) or 0
            line_total = money(cell(row, "line_total"))
            unit = money(cell(row, "unit_price"))
            listed, seller_off = money(cell(row, "list_price")), money(cell(row, "seller_discount"))
            if line_total is None and listed is not None and seller_off is not None:
                # Giá gốc x qty - the seller's discount of the line (= Giá ưu đãi x qty when Shopee fills it).
                line_total = max(round(listed * qty - seller_off), 0)
                unit = round(line_total / qty) if qty else unit
            elif line_total is not None:
                line_total += money(cell(row, "platform_discount")) or 0
            if line_total is None and unit is not None:
                line_total = round(unit * qty)
            if unit is None and line_total is not None and qty:
                unit = round(line_total / qty)
            total = money(cell(row, "order_total"))
            voucher = money(cell(row, "shop_voucher"))
        except ValueError as exc:
            errors.append({"_error": str(exc), "external_id": raw_id})
            continue
        if ordered_at is None:
            errors.append({"_error": "missing_required", "external_id": raw_id})
            continue
        order = orders.get(raw_id)
        if order is None:
            if len(orders) >= MAX_ORDERS:
                break
            buyer = buyer_id(cell(row, "buyer"), org, platform, env)
            customer = None
            if buyer is not None:
                customer = {"external_id": f"{platform}:{buyer}", "display_name": f"Khách {channel} #{buyer[:6]}",
                            "province": _text(cell(row, "province"), 100), "segment": channel}
            order = orders[raw_id] = {
                "external_id": raw_id, "ordered_at": ordered_at, "status": status_of(cell(row, "status"), cell(row, "return_type")),
                "channel": channel, "discount": 0, "customer_external_id": customer["external_id"] if customer else None,
                "_order_total": total, "_line_sum": 0, "_voucher": voucher or 0, "lines": [], "products": {}, "customer": customer,
                "recipient": recipient_of(cell, row), "fees": fees_of(cell, row)}
        sku = _text(cell(row, "sku"), 200)
        name = _text(cell(row, "name"), 250)
        variation = _text(cell(row, "variation"), 45)
        label = f"{name} ({variation})" if name and variation else name
        if sku is None and label:
            sku = "name:" + hashlib.sha256(label.encode()).hexdigest()[:24]
        if sku is not None and label:
            order["products"][sku] = {"external_id": sku, "name": label[:300], "code": sku[:100] if not sku.startswith("name:") else None}
        order["lines"].append({"external_id": f"{raw_id}:{len(order['lines']) + 1}", "order_external_id": raw_id,
                               "product_external_id": sku, "quantity": qty, "unit_price": unit or 0,
                               "line_total": line_total or 0})
        order["_line_sum"] += line_total or 0
    out = []
    for order in orders.values():
        total = order.pop("_order_total")
        line_sum = order.pop("_line_sum")
        voucher = order.pop("_voucher")
        # Revenue of the shop: goods after the shop's own discounts and voucher. The export's order total is what the
        # buyer paid (after platform vouchers, with shipping), so it is used only when the lines carry no amount.
        order["total"] = max(line_sum - voucher, 0) if line_sum > 0 else (total if total is not None else 0)
        order["discount"] = min(voucher, line_sum) if line_sum > 0 else 0
        order["products"] = list(order["products"].values())
        out.append(order)
    return out + errors

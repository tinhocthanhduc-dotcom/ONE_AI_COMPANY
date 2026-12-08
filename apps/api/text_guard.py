"""Checks shared by agents on text written by a model (ONE-040).

LINK finds anything a reader could follow or type into a browser. It blocks a scheme, "www.", a
common suffix in any case (abc.com, Shop1.STORE), any name followed by a lower-case suffix of two
or more letters (abc.shop, cuahang.online) and an all lower-case name followed by an upper-case
suffix (abc.SHOP). Abbreviations and names written without a space stay allowed: upper-case ones
(TP.HCM, Tp.HCM, Mr.Tuan, Q1.HCM) and the common lower-case ones (tp.hcm, mr.tuan, q.binh). An
e-mail domain is left to the restricted-value redaction (model_input), as before.

Names may hold Vietnamese letters (cửahàng.vn, Đẹp.com) and text is NFKC-normalised first, so a
full-width or ideographic dot (abc．com, abc。vn) and a bracketed dot (abc[.]shop) count as a dot (ONE-041).

PRICE finds money amounts and percentages, PHONE_LIKE long digit runs: agents that may write
numbers (Marketing) must not invent a price, a discount or a phone number. PRICE_WORDS finds the
same written in words or shorthand (một triệu, năm trăm nghìn đồng, 1tr5, 2k5, phần trăm) (ONE-041); a
number in words before a counted noun (một nghìn đơn, ba ngàn khách hàng) is a quantity (ONE-042).
"""
import re
import unicodedata

# Suffixes common enough to block in any letter case.
_KNOWN = ("com|vn|net|org|info|biz|io|me|ly|link|app|site|xyz|top|shop|store|online|tech|asia|co|tv|cc|pro|"
          "club|live|blog|news|space|website|page|dev|ai|gg|us|uk|edu|gov|mobi|digital")
# Lower-case abbreviations people write with a dot and no space before a name (tp.hcm, mr.tuan, q.binh).
_ABBREVIATIONS = "tp|tx|tt|q|p|h|x|mr|mrs|ms|dr|st|ts|ths|gs|pgs|ks|bs|cn|vp|cty|ct"
LINK = re.compile(rf"(?i:[a-z][a-z0-9+.-]*://|www\.|\b[\w-]+\.(?:{_KNOWN})\b)"
                  rf"|(?<![@\w.-])\b(?!(?i:{_ABBREVIATIONS})\.)[\w-]+\.[a-z]{{2,63}}\b"
                  r"|(?<![@\w.-])\b[a-z0-9-]*[a-z0-9][a-z0-9-]*\.[A-Z]{2,63}\b")
_MONEY_UNITS = r"đ|₫|đồng|dong|vnđ|vnd|k|nghìn|nghin|ngàn|ngan|triệu|trieu|tr|tỷ|ty|usd"
# A unit may be followed by a few digits: 1tr5 (1,5 triệu), 2k5.
PRICE = re.compile(rf"\d[\d.,]*\s*(?:{_MONEY_UNITS})(?:\d{{1,3}})?(?!\w)|[$₫]\s*\d|\d\s*%|%\s*\d", re.IGNORECASE)
_NUMBER_WORDS = ("một|mốt|hai|ba|bốn|tư|năm|lăm|sáu|bảy|bẩy|tám|chín|mười|mươi|trăm|chục|rưỡi|nửa|vài|mấy|"
                 "mot|bon|sau|bay|tam|chin|muoi|tram|chuc")
_LARGE_UNITS = "nghìn|ngàn|triệu|tỷ|tỉ|nghin|ngan|trieu|ty"
# A number in words followed by a counted noun is a quantity, not a price (ONE-042): "hơn một nghìn
# đơn", "ba ngàn khách hàng", "nửa triệu lượt xem". Anything else after "một triệu" stays blocked.
_COUNTED = ("khách|người|đơn|lượt|lần|sản|mặt|bài|bạn|thành|học|nhân|đối|cửa|hộp|chiếc|cái|bộ|máy|"
            "trang|ngày|giờ|tháng|km|mét|lít|kg|tấn|khach|nguoi|don|luot|lan|san|bai|ban|thanh|hop|chiec|cai|bo|may|ngay|gio|thang")
PRICE_WORDS = re.compile(rf"(?<!\w)(?:{_NUMBER_WORDS})\s+(?:{_LARGE_UNITS})(?!\w)(?!\s+(?:{_COUNTED})(?!\w))"
                         rf"|(?<!\w)(?:{_LARGE_UNITS}|trăm|tram)\s+(?:đồng|dong|vnđ|vnd|đ)(?!\w)"
                         r"|(?<!\w)(?:phần|phan)\s+(?:trăm|tram)(?!\w)", re.IGNORECASE)
PHONE_LIKE = re.compile(r"\d(?:[\s.]?\d){8,}")
_DOTS = str.maketrans({"\u3002": ".", "\uff61": "."})
_BRACKETED_DOT = re.compile(r"[\[({]\s*(?:\.|dot|chấm)\s*[\])}]", re.IGNORECASE)


def normalize(value):
    """NFKC (full-width letters and dots become plain ones), ideographic and bracketed dots become '.'."""
    return _BRACKETED_DOT.sub(".", unicodedata.normalize("NFKC", value).translate(_DOTS))


def has_link(value):
    return bool(LINK.search(normalize(value)))


def no_link(value):
    if has_link(value):
        raise ValueError("text must not contain links")
    return value


def no_price(value):
    """Numbers are fine (five tips, the year); money amounts, percentages and phone-like numbers are not."""
    plain = normalize(value)
    if PRICE.search(plain) or PRICE_WORDS.search(plain):
        raise ValueError("text must not contain prices or percentages; the owner adds offers")
    if PHONE_LIKE.search(plain):
        raise ValueError("text must not contain phone numbers or long digit runs")
    return value

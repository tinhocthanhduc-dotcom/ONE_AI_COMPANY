"""Checks shared by agents on text written by a model (ONE-040).

LINK finds anything a reader could follow or type into a browser. It blocks a scheme, "www.", a
common suffix in any case (abc.com, Shop1.STORE), any name followed by a lower-case suffix of two
or more letters (abc.shop, cuahang.online) and an all lower-case name followed by an upper-case
suffix (abc.SHOP). Abbreviations and names written without a space stay allowed: upper-case ones
(TP.HCM, Tp.HCM, Mr.Tuan, Q1.HCM) and the common lower-case ones (tp.hcm, mr.tuan, q.binh). An
e-mail domain is left to the restricted-value redaction (model_input), as before.

PRICE finds money amounts and percentages, PHONE_LIKE long digit runs: agents that may write
numbers (Marketing) must not invent a price, a discount or a phone number.
"""
import re

# Suffixes common enough to block in any letter case.
_KNOWN = ("com|vn|net|org|info|biz|io|me|ly|link|app|site|xyz|top|shop|store|online|tech|asia|co|tv|cc|pro|"
          "club|live|blog|news|space|website|page|dev|ai|gg|us|uk|edu|gov|mobi|digital")
# Lower-case abbreviations people write with a dot and no space before a name (tp.hcm, mr.tuan, q.binh).
_ABBREVIATIONS = "tp|tx|tt|q|p|h|x|mr|mrs|ms|dr|st|ts|ths|gs|pgs|ks|bs|cn|vp|cty|ct"
LINK = re.compile(rf"(?i:[a-z][a-z0-9+.-]*://|www\.|\b[a-z0-9-]+\.(?:{_KNOWN})\b)"
                  rf"|(?<![@\w.-])\b(?!(?i:{_ABBREVIATIONS})\.)[A-Za-z0-9-]+\.[a-z]{{2,63}}\b"
                  r"|(?<![@\w.-])\b[a-z0-9-]*[a-z0-9][a-z0-9-]*\.[A-Z]{2,63}\b")
_MONEY_UNITS = r"đ|₫|đồng|dong|vnđ|vnd|k|nghìn|nghin|ngàn|ngan|triệu|trieu|tr|tỷ|ty|usd"
PRICE = re.compile(rf"\d[\d.,]*\s*(?:{_MONEY_UNITS})(?!\w)|[$₫]\s*\d|\d\s*%|%\s*\d", re.IGNORECASE)
PHONE_LIKE = re.compile(r"\d(?:[\s.]?\d){8,}")


def no_link(value):
    if LINK.search(value):
        raise ValueError("text must not contain links")
    return value


def no_price(value):
    """Numbers are fine (five tips, the year); money amounts, percentages and phone-like numbers are not."""
    if PRICE.search(value):
        raise ValueError("text must not contain prices or percentages; the owner adds offers")
    if PHONE_LIKE.search(value):
        raise ValueError("text must not contain phone numbers or long digit runs")
    return value

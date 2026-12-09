"""E-invoice draft file for ONE's own invoices (ONE-058 PR1, level C).

ONE builds an .xlsx the owner imports into the e-invoice software (MISA meInvoice, Viettel S-Invoice, ...)
and issues there. ONE never chooses the VAT rate or whether a price includes VAT: the owner states both on
every export, because the rate depends on the service and on the reduction rules in force at the time.
Nothing is sent anywhere; no model sees this data.
"""
import io
import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

import openpyxl
from openpyxl.styles import Font
from pydantic import BaseModel, ConfigDict, Field

# Rate code -> percent. KCT: not subject to VAT; KKKNT: not declared/paid. Both carry no tax line.
VAT_RATES = {"0": 0, "5": 5, "8": 8, "10": 10, "KCT": 0, "KKKNT": 0}
MAX_EXPORT = 100
TAX_CODE = re.compile(r"^[0-9]{10}(-[0-9]{3})?$")
REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9/._-]{0,59}$")
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

COLUMNS = ("STT", "Số chứng từ ONE", "Ngày chứng từ ONE", "Tên đơn vị mua", "Mã số thuế người mua", "Địa chỉ người mua",
           "Email nhận hóa đơn", "Hình thức thanh toán", "Tên hàng hóa, dịch vụ", "Đơn vị tính", "Số lượng", "Đơn giá",
           "Thành tiền chưa thuế", "Thuế suất", "Tiền thuế GTGT", "Tổng tiền thanh toán", "Loại tiền", "Cần kiểm tra")
GUIDE = (
    "Bản NHÁP do ONE soạn từ sổ cái. ONE không phát hành hóa đơn và không gửi gì cho cơ quan thuế.",
    "Thuế suất và cách tính (giá đã gồm thuế hay chưa) do người xuất file chọn: {rate}, {mode}.",
    "Nhập file vào phần mềm hóa đơn điện tử (chức năng nhập từ Excel), ghép cột theo tiêu đề dòng 1.",
    "Kiểm tra cột 'Cần kiểm tra', mẫu số, ký hiệu, ngày lập trước khi ký phát hành.",
    "Sau khi phát hành, ghi ký hiệu-số hóa đơn vào ONE (trang Hóa đơn điện tử) để không xuất trùng.",
    ("Giá đã gồm thuế: tiền thuế = tổng - tiền chưa thuế. Nếu phần mềm tự tính lại thuế từ đơn giá, có dòng lệch 1 đồng "
     "(đã đánh dấu ở cột 'Cần kiểm tra'): sửa tiền thuế cho tổng khớp sổ cái trước khi phát hành."),
)


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BuyerInfo(_Body):
    legal_name: str = Field(default="", max_length=400)
    tax_code: str = Field(default="", max_length=14)
    address: str = Field(default="", max_length=400)
    invoice_email: str = Field(default="", max_length=254)


class ExportRequest(_Body):
    invoice_ids: list[UUID] = Field(min_length=1, max_length=MAX_EXPORT)
    vat_rate: str
    # No default: the owner must say whether the ledger amount already includes VAT.
    amount_includes_vat: bool


class RefCreate(_Body):
    ref: str = Field(min_length=1, max_length=60)
    issued_on: date


def clean(value):
    """One line of text: control characters and surrounding spaces removed."""
    return re.sub(r"[\x00-\x1f\x7f]+", " ", value or "").strip()


def valid_buyer(info):
    """Cleaned buyer fields, or None when the tax code or e-mail is malformed."""
    out = {k: clean(getattr(info, k)) for k in ("legal_name", "tax_code", "address", "invoice_email")}
    if out["tax_code"] and not TAX_CODE.match(out["tax_code"]):
        return None
    if out["invoice_email"] and not EMAIL.match(out["invoice_email"]):
        return None
    return out


def split_amount(amount, rate_code, includes_vat):
    """(amount before tax, tax, total) in whole VND, rounded half-up; total is exact when VAT is included."""
    percent = VAT_RATES[rate_code]
    amount = int(amount)
    if includes_vat:
        net = int((Decimal(amount) * 100 / (100 + percent)).quantize(Decimal(1), rounding=ROUND_HALF_UP))
        return net, amount - net, amount
    tax = int((Decimal(amount) * percent / 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    return amount, tax, amount + tax


def missing(row):
    """What the owner should complete before issuing; the file is still produced."""
    out = []
    if not clean(row["legal_name"]):
        out.append("tên pháp lý")
    if row["tax_code"] and not clean(row["address"]):
        out.append("địa chỉ")
    if not row["invoice_email"]:
        out.append("email nhận hóa đơn")
    return out


def recomputed_tax_differs(net, tax, rate_code):
    """True when software that recomputes tax from the pre-tax amount would get a different tax (review #148 L1)."""
    again = int((Decimal(net) * VAT_RATES[rate_code] / 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    return again != tax


def rate_label(rate_code):
    return f"{rate_code}%" if rate_code.isdigit() else rate_code


def _text(cell, value):
    # Always a string cell: openpyxl would otherwise store "=..." as a formula (CSV/formula injection).
    cell.value = value
    cell.data_type = "s"


def build_xlsx(rows, rate_code, includes_vat):
    """The workbook bytes: sheet 'HoaDon' with one line per invoice, sheet 'HuongDan' with the guide."""
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "HoaDon"
    for col, title in enumerate(COLUMNS, start=1):
        _text(sheet.cell(row=1, column=col), title)
        sheet.cell(row=1, column=col).font = Font(bold=True)
    for i, row in enumerate(rows, start=2):
        net, tax, total = split_amount(row["amount_minor"], rate_code, includes_vat)
        values = (
            i - 1, row["number"], row["issue_date"].isoformat(), clean(row["legal_name"]) or clean(row["name"]),
            row["tax_code"], clean(row["address"]), row["invoice_email"], "TM/CK", clean(row["description"]),
            "Tháng" if row["period_month"] else "Lần", 1, net, net, rate_label(rate_code), tax, total, "VND",
            ", ".join(missing(row) + (["thuế tính lại lệch 1 đồng"] if includes_vat and recomputed_tax_differs(
                net, tax, rate_code) else [])),
        )
        for col, value in enumerate(values, start=1):
            cell = sheet.cell(row=i, column=col)
            if isinstance(value, int):
                cell.value = value
            else:
                _text(cell, value)
    guide = book.create_sheet("HuongDan")
    mode = "số tiền trong sổ cái ĐÃ gồm thuế" if includes_vat else "số tiền trong sổ cái CHƯA gồm thuế"
    for i, line in enumerate(GUIDE, start=1):
        _text(guide.cell(row=i, column=1), line.format(rate=rate_label(rate_code), mode=mode))
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()

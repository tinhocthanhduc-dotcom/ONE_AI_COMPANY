"""ONE-234 (DATA-CONTRACT §158): mail the founder a fixed text when something destructive was done on the admin page.

If somebody else ever gets into that page, the founder learns it from their own mailbox. The address comes from
ONE_FOUNDER_EMAIL of the worker, never from the database. A second copy after an unclear delivery does no harm, so
unlike customer mail an unclear result is simply tried again.
"""
from zoneinfo import ZoneInfo

from channels import RejectedDelivery, UnknownDelivery
from outbound_email import valid_address
from sqlalchemy import text

ACTIONS = {
    "platform.org_suspend": "Tạm ngưng tổ chức", "platform.org_reset": "Làm sạch dữ liệu tổ chức",
    "platform.org_delete": "Xóa tổ chức (còn khôi phục được 30 ngày)", "platform.org_purged": "Xóa hẳn tổ chức",
    "platform.org_from_backup": "Khôi phục tổ chức từ file sao lưu", "platform.owner_password": "Đặt lại mật khẩu chủ tổ chức",
}


def address(env):
    """The founder's address, or None (nothing is mailed)."""
    value = (env.get("ONE_FOUNDER_EMAIL") or "").strip()
    return value if valid_address(value) else None


def message(to, event):
    what = ACTIONS[event["action"]]
    when = event["happened_at"].astimezone(ZoneInfo("Asia/Ho_Chi_Minh")).strftime("%H:%M ngày %d/%m/%Y")
    name = " ".join(str(event["organization"]).split())[:300]
    return {"to": to, "subject": f"[ONE] {what}", "body": (
        f"Vừa có thao tác trên trang quản trị nền tảng ONE:\n\n- Thao tác: {what}\n- Tổ chức: {name}\n- Lúc: {when} (giờ Việt Nam)\n\n"
        "Nếu là anh/chị làm thì bỏ qua thư này. Nếu không phải, đổi ngay mật khẩu và mã xác thực của tài khoản quản trị "
        "nền tảng, rồi xem lại nhật ký.\n")}


def run_once(engine, channel, to):
    """Tell about at most one event. True: told; False: tried and refused (tried again later); None: nothing to tell."""
    with engine.begin() as conn:
        event = conn.execute(text("SELECT * FROM platform_notice_next()")).mappings().first()
    if event is None:
        return None
    try:
        channel.send(str(event["event_id"]), message(to, event))
    except (RejectedDelivery, UnknownDelivery):
        return False
    with engine.begin() as conn:
        conn.execute(text("SELECT platform_notice_sent(:e)"), {"e": event["event_id"]})
    return True

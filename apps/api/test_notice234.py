"""ONE-234 (DATA-CONTRACT §158): destructive platform actions reach the founder's mailbox, once, and nothing else does."""
from uuid import uuid4

import outbound_email
import platform_notice
import pytest
from channels import RejectedDelivery, UnknownDelivery
from main import engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from test_admin169 import admin, csrf, setup  # noqa: F401  (fixtures)
from test_admin173 import create, ctx, org_id, signed_in  # noqa: F401  (fixture)

TO = "chu@one.invalid"


class Mail:
    def __init__(self, error=None):
        self.sent, self.error = [], error

    def send(self, key, payload):
        outbound_email.check_payload(payload)
        if self.error:
            raise self.error
        self.sent.append((key, payload))


@pytest.fixture
def quiet(ctx):  # noqa: F811
    """Everything before the test counts as told."""
    done = "INSERT INTO platform_notices(event_id, sent_at) SELECT id, now() FROM platform_audit_events ON CONFLICT DO NOTHING"
    with ctx["engine"].begin() as c:
        c.execute(text(done))
    yield ctx
    with ctx["engine"].begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("DELETE FROM platform_audit_events WHERE admin_id IS NULL"))  # the events this file made up
        c.execute(text(done))


def drain(mail):
    results = []
    while (r := platform_notice.run_once(engine(), mail, TO)) is not None:
        results.append(r)
    return results


def test_nc_234_01_a_destructive_action_is_told_once(quiet):
    c = signed_in(quiet)
    assert create(c).status_code == 200  # creating is not destructive
    org = org_id(quiet["engine"], "admin173-a")
    mail = Mail()
    assert drain(mail) == []
    data = {"csrf": csrf(c.get(f"/org/{org}")), "status": "suspended", "slug": "admin173-a"}
    assert c.post(f"/org/{org}/status", data=data).status_code == 200
    assert drain(mail) == [True] and drain(mail) == []
    (_, payload), = mail.sent
    assert payload["to"] == TO and payload["subject"] == "[ONE] Tạm ngưng tổ chức"
    assert "Công ty Thử 173 (admin173-a)" in payload["body"] and "giờ Việt Nam" in payload["body"]


def event(engine_, action, org=None, age="0 minutes"):
    eid = uuid4()
    with engine_.begin() as c:
        c.execute(text("""INSERT INTO platform_audit_events(id, action, organization_id, created_at)
          VALUES (:i, :a, :o, now() - CAST(:g AS interval))"""), {"i": eid, "a": action, "o": org, "g": age})
    return eid


def test_nc_234_02_refused_mail_is_tried_again_six_times(quiet):
    eid = event(quiet["engine"], "platform.org_purged", uuid4())
    for error in (RejectedDelivery("auth_failed"), UnknownDelivery()):
        bad = Mail(error)
        assert platform_notice.run_once(engine(), bad, TO) is False
        assert platform_notice.run_once(engine(), bad, TO) is None  # not again within ten minutes
        with quiet["engine"].begin() as c:
            c.execute(text("UPDATE platform_notices SET tried_at = now() - interval '11 minutes' WHERE event_id = :e"), {"e": eid})
    good = Mail()
    assert drain(good) == [True] and good.sent[0][0] == str(eid)
    other = event(quiet["engine"], "platform.org_reset")
    with quiet["engine"].begin() as c:
        c.execute(text("INSERT INTO platform_notices VALUES (:e, 6, now() - interval '1 day', NULL)"), {"e": other})
    assert drain(good) == []


def test_nc_234_06_a_delivered_mail_is_never_sent_again(quiet):
    eid = event(quiet["engine"], "platform.org_reset")
    mail = Mail()
    assert drain(mail) == [True]
    with quiet["engine"].begin() as c:
        assert c.scalar(text("SELECT sent_at IS NOT NULL FROM platform_notices WHERE event_id = :e"), {"e": eid})
        c.execute(text("UPDATE platform_notices SET tried_at = now() - interval '11 minutes' WHERE event_id = :e"), {"e": eid})
    assert drain(mail) == [] and len(mail.sent) == 1


def test_nc_234_03_only_destructive_and_recent(quiet):
    for action in ("platform.login", "platform.backup", "platform.org_rename", "platform.org_create", "platform.org_restore"):
        event(quiet["engine"], action)
    event(quiet["engine"], "platform.org_delete", age="4 days")
    assert drain(Mail()) == []
    for action in platform_notice.ACTIONS:
        event(quiet["engine"], action)
    mail = Mail()
    assert drain(mail) == [True] * len(platform_notice.ACTIONS)


def test_nc_234_04_the_app_role_reads_no_platform_table():
    for sql in ("SELECT * FROM platform_notices", "SELECT * FROM platform_audit_events", "DELETE FROM platform_notices"):
        with pytest.raises(DBAPIError, match="permission denied"), engine().begin() as c:
            c.execute(text(sql))


def test_nc_234_05_the_address_comes_from_the_environment():
    assert platform_notice.address({"ONE_FOUNDER_EMAIL": f" {TO} "}) == TO
    for bad in ({}, {"ONE_FOUNDER_EMAIL": ""}, {"ONE_FOUNDER_EMAIL": "a@b.vn, c@d.vn"}, {"ONE_FOUNDER_EMAIL": "x"}):
        assert platform_notice.address(bad) is None

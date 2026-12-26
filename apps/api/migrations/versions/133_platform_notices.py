"""ONE-234: tell the founder by e-mail when something destructive was done on the platform admin page (§158).

The admin page has no way out to the internet, so it only writes platform_audit_events as before. The worker asks
platform_notice_next() for an event nobody was told about, mails a fixed text and confirms with platform_notice_sent().
one_app learns only what the mail says (action, organization, time), one event at a time, and still reads no platform
table. Events before this migration count as told.
"""
from alembic import op

revision = "133_platform_notices"
down_revision = "132_platform_restore"
branch_labels = None
depends_on = None

FUNCTIONS = "platform_notice_next(), platform_notice_sent(uuid)"


def upgrade():
    op.execute(f"""
    CREATE TABLE platform_notices (
      event_id uuid PRIMARY KEY,  -- platform_audit_events.id; no foreign key, that table stays locked to itself
      attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
      tried_at timestamptz,
      sent_at timestamptz
    );
    REVOKE ALL ON platform_notices FROM PUBLIC, one_app;
    INSERT INTO platform_notices(event_id, sent_at) SELECT id, now() FROM platform_audit_events;

    -- The oldest event to tell, taken for ten minutes: a worker that dies leaves it to the next try. Six tries at most.
    CREATE FUNCTION platform_notice_next() RETURNS TABLE(event_id uuid, action text, organization text, happened_at timestamptz,
        attempt integer) LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    #variable_conflict use_column
    DECLARE
      v_event public.platform_audit_events%ROWTYPE;
      v_attempt integer;
    BEGIN
      IF NOT pg_try_advisory_xact_lock(hashtext('one.platform_notice')) THEN RETURN; END IF;
      SELECT e.* INTO v_event FROM public.platform_audit_events e LEFT JOIN public.platform_notices n ON n.event_id = e.id
        WHERE e.created_at > now() - interval '3 days'
          AND e.action IN ('platform.org_suspend', 'platform.org_reset', 'platform.org_delete', 'platform.org_purged',
                           'platform.org_from_backup', 'platform.owner_password')
          AND (n.event_id IS NULL OR (n.sent_at IS NULL AND n.attempts < 6 AND n.tried_at < now() - interval '10 minutes'))
        ORDER BY e.created_at, e.id LIMIT 1;
      IF NOT FOUND THEN RETURN; END IF;
      INSERT INTO public.platform_notices AS n (event_id, attempts, tried_at) VALUES (v_event.id, 1, now())
        ON CONFLICT (event_id) DO UPDATE SET attempts = n.attempts + 1, tried_at = now() RETURNING n.attempts INTO v_attempt;
      RETURN QUERY SELECT v_event.id, v_event.action, coalesce((SELECT o.name || ' (' || o.slug || ')' FROM public.organizations o
        WHERE o.id = v_event.organization_id), v_event.organization_id::text), v_event.created_at, v_attempt;
    END $$;

    CREATE FUNCTION platform_notice_sent(p_event uuid) RETURNS void
      LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      UPDATE public.platform_notices SET sent_at = now() WHERE event_id = p_event AND sent_at IS NULL;
    $$;
    REVOKE ALL ON FUNCTION {FUNCTIONS} FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION {FUNCTIONS} TO one_app;
    """)


def downgrade():
    op.execute(f"DROP FUNCTION {FUNCTIONS}; DROP TABLE platform_notices;")

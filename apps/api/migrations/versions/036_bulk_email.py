"""ONE-053: owner-approved bulk e-mail through Brevo (ADR-0006 D6, Founder point 2; Decree 91/2020).

- channel_connections may hold one live `brevo` connection per organization (sender identity and a
  sealed Brevo API key); outbound_channel_secret() already serves it to the action being sent.
- bulk_email_recipients: one row per (outbound action, consent). The worker records 'sending' before
  each call to Brevo, so a crash or lost response never leads to a second e-mail (no idempotency key
  at Brevo, review #107 L3). Status only moves forward. No address is stored here.
- outbound_consent_address(): the sealed address of one consent, only for an action of the current
  tenant that is being sent on the brevo channel, only for a consent named in its approval, and only
  while that consent is still granted, an e-mail consent and not erased. The filter at send time is
  therefore enforced by the database, not only by the worker.
- Review #132 L1: erasing a person's data also replaces the free-text consent evidence (which may name
  them) with a fixed text; the transition trigger allows that change only together with the erasure.
"""
from alembic import op

revision = "036_bulk_email"
down_revision = "035_contact_consents"
branch_labels = None
depends_on = None

ERASE_FN_NEW = """
    CREATE OR REPLACE FUNCTION contact_consent_transition() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF NEW.status IS DISTINCT FROM OLD.status THEN
        IF OLD.status <> 'granted' OR NEW.status = 'granted' THEN
          RAISE EXCEPTION 'consent status only moves away from granted, once' USING ERRCODE = '42501';
        END IF;
      ELSIF NEW.status_at IS DISTINCT FROM OLD.status_at OR NEW.status_via IS DISTINCT FROM OLD.status_via THEN
        RAISE EXCEPTION 'consent status time and channel are fixed' USING ERRCODE = '42501';
      END IF;
      IF NEW.address_sealed IS DISTINCT FROM OLD.address_sealed OR NEW.address_key_id IS DISTINCT FROM OLD.address_key_id
         OR NEW.address_hint IS DISTINCT FROM OLD.address_hint OR NEW.label IS DISTINCT FROM OLD.label
         OR NEW.erased_at IS DISTINCT FROM OLD.erased_at OR NEW.erased_by IS DISTINCT FROM OLD.erased_by
         OR NEW.evidence IS DISTINCT FROM OLD.evidence THEN
        IF OLD.erased_at IS NOT NULL OR NEW.erased_at IS NULL THEN
          RAISE EXCEPTION 'contact details change only by erasure, once' USING ERRCODE = '42501';
        END IF;
        IF NEW.evidence <> 'Đã xóa theo yêu cầu của người được ghi' THEN
          RAISE EXCEPTION 'erasure replaces the evidence with the fixed text' USING ERRCODE = '42501';
        END IF;
      END IF;
      RETURN NEW;
    END $$;
"""
ERASE_FN_OLD = """
    CREATE OR REPLACE FUNCTION contact_consent_transition() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF NEW.status IS DISTINCT FROM OLD.status THEN
        IF OLD.status <> 'granted' OR NEW.status = 'granted' THEN
          RAISE EXCEPTION 'consent status only moves away from granted, once' USING ERRCODE = '42501';
        END IF;
      ELSIF NEW.status_at IS DISTINCT FROM OLD.status_at OR NEW.status_via IS DISTINCT FROM OLD.status_via THEN
        RAISE EXCEPTION 'consent status time and channel are fixed' USING ERRCODE = '42501';
      END IF;
      IF NEW.address_sealed IS DISTINCT FROM OLD.address_sealed OR NEW.address_key_id IS DISTINCT FROM OLD.address_key_id
         OR NEW.address_hint IS DISTINCT FROM OLD.address_hint OR NEW.label IS DISTINCT FROM OLD.label
         OR NEW.erased_at IS DISTINCT FROM OLD.erased_at OR NEW.erased_by IS DISTINCT FROM OLD.erased_by THEN
        IF OLD.erased_at IS NOT NULL OR NEW.erased_at IS NULL THEN
          RAISE EXCEPTION 'contact details change only by erasure, once' USING ERRCODE = '42501';
        END IF;
      END IF;
      RETURN NEW;
    END $$;
"""
TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"


def upgrade():
    op.execute(f"""
    ALTER TABLE channel_connections DROP CONSTRAINT channel_connections_channel_check;
    ALTER TABLE channel_connections ADD CONSTRAINT channel_connections_channel_check
      CHECK (channel IN ('wordpress', 'facebook_page', 'brevo'));

    CREATE TABLE bulk_email_recipients (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      action_id uuid NOT NULL, consent_id uuid NOT NULL,
      status text NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'sending', 'sent', 'failed', 'unknown', 'skipped')),
      error_code varchar(40) CHECK (error_code IS NULL OR error_code ~ '^[a-z_]{{1,40}}$'),
      provider_message_id varchar(255),
      created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE (organization_id, action_id, consent_id),
      FOREIGN KEY (organization_id, consent_id) REFERENCES contact_consents(organization_id, id)
    );
    CREATE INDEX bulk_email_recipients_consent ON bulk_email_recipients (organization_id, consent_id, updated_at);
    ALTER TABLE bulk_email_recipients ADD CONSTRAINT bulk_email_recipients_action
      FOREIGN KEY (action_id) REFERENCES outbound_actions(id);
    ALTER TABLE bulk_email_recipients ENABLE ROW LEVEL SECURITY;
    ALTER TABLE bulk_email_recipients FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON bulk_email_recipients USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE TRIGGER bulk_email_recipients_no_delete BEFORE DELETE ON bulk_email_recipients
      FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER bulk_email_recipients_no_truncate BEFORE TRUNCATE ON bulk_email_recipients
      FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    REVOKE ALL ON bulk_email_recipients FROM PUBLIC, one_app;
    GRANT SELECT ON bulk_email_recipients TO one_app;
    GRANT INSERT (id, organization_id, action_id, consent_id) ON bulk_email_recipients TO one_app;
    GRANT UPDATE (status, error_code, provider_message_id, updated_at) ON bulk_email_recipients TO one_app;

    -- pending -> sending | skipped; sending -> sent | failed | unknown; nothing else, ever.
    CREATE FUNCTION bulk_email_recipient_transition() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
           (OLD.status = 'pending' AND NEW.status IN ('sending', 'skipped'))
        OR (OLD.status = 'sending' AND NEW.status IN ('sent', 'failed', 'unknown'))) THEN
        RAISE EXCEPTION 'bulk e-mail recipient status only moves forward' USING ERRCODE = '42501';
      END IF;
      IF NEW.status = OLD.status AND (NEW.error_code IS DISTINCT FROM OLD.error_code
         OR NEW.provider_message_id IS DISTINCT FROM OLD.provider_message_id) THEN
        RAISE EXCEPTION 'bulk e-mail recipient result is fixed' USING ERRCODE = '42501';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER bulk_email_recipients_transition BEFORE UPDATE ON bulk_email_recipients
      FOR EACH ROW EXECUTE FUNCTION bulk_email_recipient_transition();

    -- The function below runs as one_owner, which FORCE RLS binds too; it filters the tenant itself.
    CREATE POLICY consent_address_read ON contact_consents FOR SELECT TO one_owner USING (true);
    CREATE FUNCTION outbound_consent_address(p_execution_key uuid, p_consent_id uuid)
      RETURNS TABLE(address_sealed bytea, address_key_id varchar)
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,public AS $$
      SELECT k.address_sealed, k.address_key_id
      FROM public.outbound_actions a
      JOIN public.approvals p ON p.organization_id = a.organization_id AND p.id = a.approval_id
      JOIN public.contact_consents k ON k.organization_id = a.organization_id AND k.id = p_consent_id
      WHERE a.execution_key = p_execution_key
        AND a.organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid
        AND a.channel = 'brevo' AND p.action_type = 'outbound.email_bulk'
        AND a.status = 'sending' AND a.lease_expires_at > clock_timestamp()
        AND jsonb_typeof(p.action_payload->'consent_ids') = 'array'
        AND p.action_payload->'consent_ids' @> to_jsonb(ARRAY[p_consent_id::text])
        AND k.channel = 'email' AND k.status = 'granted' AND k.erased_at IS NULL AND k.address_sealed IS NOT NULL
    $$;
    REVOKE ALL ON FUNCTION outbound_consent_address(uuid, uuid) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION outbound_consent_address(uuid, uuid) TO one_app;

    -- Review #132 L1: erasure also replaces the free-text evidence (it may name the person) with a fixed text.
    GRANT UPDATE (evidence) ON contact_consents TO one_app;
    """)
    op.execute(ERASE_FN_NEW)
    # People erased before this migration: same replacement (the transition trigger would refuse it).
    op.execute("""
    ALTER TABLE contact_consents DISABLE TRIGGER contact_consents_transition;
    UPDATE contact_consents SET evidence = 'Đã xóa theo yêu cầu của người được ghi' WHERE erased_at IS NOT NULL;
    ALTER TABLE contact_consents ENABLE TRIGGER contact_consents_transition;
    """)


def downgrade():
    op.execute(ERASE_FN_OLD)
    op.execute("REVOKE UPDATE (evidence) ON contact_consents FROM one_app")
    op.execute("""
    ALTER TABLE bulk_email_recipients NO FORCE ROW LEVEL SECURITY;
    ALTER TABLE channel_connections NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM bulk_email_recipients) THEN
        RAISE EXCEPTION 'bulk e-mail records would be lost';
      END IF;
      IF EXISTS (SELECT 1 FROM channel_connections WHERE channel = 'brevo' AND deleted_at IS NULL) THEN
        RAISE EXCEPTION 'brevo connections would be lost';
      END IF;
    END $$;
    DELETE FROM channel_connections WHERE channel = 'brevo';
    ALTER TABLE channel_connections FORCE ROW LEVEL SECURITY;
    ALTER TABLE channel_connections DROP CONSTRAINT channel_connections_channel_check;
    ALTER TABLE channel_connections ADD CONSTRAINT channel_connections_channel_check
      CHECK (channel IN ('wordpress', 'facebook_page'));
    DROP FUNCTION outbound_consent_address(uuid, uuid);
    DROP POLICY consent_address_read ON contact_consents;
    DROP TABLE bulk_email_recipients;
    DROP FUNCTION bulk_email_recipient_transition();
    """)

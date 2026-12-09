"""ONE-052: consent register for marketing messages (ADR-0006 D6, Founder point 1; Law 91/2025, Decree 91/2020).

One row per (organization, channel, address, purpose). The address is sealed with the channel public key
(the API cannot open it, and one_app cannot even SELECT the sealed column); an HMAC of the normalized address
is kept for de-duplication and as the suppression list. Consent facts (when, how, evidence) never change.
Status only moves away from 'granted' and never back; erasure wipes the address and name but keeps the hash
so the person is never contacted again. Rows are never deleted (records kept at least one year).
"""
from alembic import op

revision = "035_contact_consents"
down_revision = "034_facebook_insights"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
VISIBLE = """id, organization_id, channel, address_hash, address_key_id, address_hint, label, purpose, source, consent_at,
  evidence, status, status_at, status_via, recorded_by, created_at, erased_at, erased_by"""


def upgrade():
    op.execute(f"""
    CREATE TABLE contact_consents (
      id uuid PRIMARY KEY, organization_id uuid NOT NULL REFERENCES organizations(id),
      channel text NOT NULL CHECK (channel IN ('email', 'phone')),
      address_hash bytea NOT NULL CHECK (length(address_hash) = 32),
      address_sealed bytea CHECK (address_sealed IS NULL OR length(address_sealed) BETWEEN 49 AND 2048),
      address_key_id varchar(16),
      address_hint varchar(80) NOT NULL DEFAULT '',
      label varchar(200) NOT NULL DEFAULT '',
      purpose text NOT NULL DEFAULT 'marketing' CHECK (purpose IN ('marketing')),
      source text NOT NULL CHECK (source IN ('form', 'in_person', 'phone_call', 'website', 'import', 'other')),
      consent_at timestamptz NOT NULL,
      evidence varchar(500) NOT NULL CHECK (length(btrim(evidence)) > 0),
      status text NOT NULL DEFAULT 'granted' CHECK (status IN ('granted', 'withdrawn', 'bounced', 'complained')),
      status_at timestamptz,
      status_via text CHECK (status_via IN ('owner', 'link', 'provider')),
      recorded_by uuid NOT NULL,
      created_at timestamptz NOT NULL DEFAULT now(),
      erased_at timestamptz, erased_by uuid,
      UNIQUE (organization_id, id),
      UNIQUE (organization_id, channel, address_hash, purpose),
      FOREIGN KEY (organization_id, recorded_by) REFERENCES memberships(organization_id, user_id),
      FOREIGN KEY (organization_id, erased_by) REFERENCES memberships(organization_id, user_id),
      CHECK ((status = 'granted') = (status_at IS NULL AND status_via IS NULL)),
      CHECK ((address_sealed IS NULL) = (address_key_id IS NULL)),
      CHECK ((erased_at IS NULL) = (erased_by IS NULL)),
      CHECK (erased_at IS NULL OR (address_sealed IS NULL AND address_hint = '' AND label = '' AND status <> 'granted')),
      CHECK (erased_at IS NOT NULL OR address_sealed IS NOT NULL)
    );
    CREATE INDEX contact_consents_status ON contact_consents (organization_id, channel, status);
    ALTER TABLE contact_consents ENABLE ROW LEVEL SECURITY;
    ALTER TABLE contact_consents FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON contact_consents USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE TRIGGER contact_consents_no_delete BEFORE DELETE ON contact_consents
      FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER contact_consents_no_truncate BEFORE TRUNCATE ON contact_consents
      FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    REVOKE ALL ON contact_consents FROM PUBLIC, one_app;
    -- Every column except the sealed address: the API stores it but never reads it back.
    GRANT SELECT ({VISIBLE}) ON contact_consents TO one_app;
    -- No status columns: a new row is always a fresh consent.
    GRANT INSERT (id, organization_id, channel, address_hash, address_sealed, address_key_id, address_hint, label, source,
      consent_at, evidence, recorded_by) ON contact_consents TO one_app;
    GRANT UPDATE (status, status_at, status_via, address_sealed, address_key_id, address_hint, label, erased_at, erased_by)
      ON contact_consents TO one_app;

    -- granted -> withdrawn|bounced|complained, once; erasure wipes the address once and only clears values.
    CREATE FUNCTION contact_consent_transition() RETURNS trigger LANGUAGE plpgsql AS $$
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
    CREATE TRIGGER contact_consents_transition BEFORE UPDATE ON contact_consents
      FOR EACH ROW EXECUTE FUNCTION contact_consent_transition();
    """)


def downgrade():
    # Refuse to drop consent records; RLS would hide other tenants' rows from the check.
    op.execute("""
    ALTER TABLE contact_consents NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM contact_consents) THEN
        RAISE EXCEPTION 'consent records would be lost';
      END IF;
    END $$;
    DROP TABLE contact_consents;
    DROP FUNCTION contact_consent_transition();
    """)

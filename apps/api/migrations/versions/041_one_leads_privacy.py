"""Privacy notice versions and erasure for ONE's lead funnel (ONE-064, review #146 M1, Law 91/2025).

- `one_form_versions`: the exact notice and consent-box text the public form showed, kept once per version
  (insert-only), so a lead's consent can be traced to the words the person saw.
- `one_leads.form_version`: which version a form lead saw (NULL for leads entered by staff).
- Erasure on request: the owner blanks the contact name, contact address, need and note once
  (`erased_at`, `erased_by`); afterwards those stay erased. The row and its stage history remain.
"""
from alembic import op

revision = "041_one_leads_privacy"
down_revision = "040_einvoice_drafts"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
ERASED = "'[đã xóa]'"


def upgrade():
    op.execute(f"""
    CREATE TABLE one_form_versions (
      organization_id uuid NOT NULL REFERENCES organizations(id),
      version varchar(40) NOT NULL CHECK (version ~ '^[a-z0-9-]{{1,40}}$'),
      notice text NOT NULL CHECK (length(notice) BETWEEN 1 AND 8000),
      consent_text text NOT NULL CHECK (length(consent_text) BETWEEN 1 AND 1000),
      created_at timestamptz NOT NULL DEFAULT now(),
      PRIMARY KEY (organization_id, version)
    );
    ALTER TABLE one_form_versions ENABLE ROW LEVEL SECURITY;
    ALTER TABLE one_form_versions FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON one_form_versions USING ({TENANT}) WITH CHECK ({TENANT});
    CREATE TRIGGER one_form_versions_no_update BEFORE UPDATE ON one_form_versions
      FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER one_form_versions_no_delete BEFORE DELETE ON one_form_versions
      FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
    CREATE TRIGGER one_form_versions_no_truncate BEFORE TRUNCATE ON one_form_versions
      FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();
    REVOKE ALL ON one_form_versions FROM PUBLIC, one_app;
    GRANT SELECT, INSERT ON one_form_versions TO one_app;

    ALTER TABLE one_leads
      ADD COLUMN form_version varchar(40),
      ADD COLUMN erased_at timestamptz,
      ADD COLUMN erased_by uuid,
      ADD CONSTRAINT one_leads_form_version FOREIGN KEY (organization_id, form_version)
        REFERENCES one_form_versions(organization_id, version),
      ADD CONSTRAINT one_leads_erased_by FOREIGN KEY (organization_id, erased_by)
        REFERENCES memberships(organization_id, user_id),
      ADD CONSTRAINT one_leads_erased_shape CHECK ((erased_at IS NULL) = (erased_by IS NULL)),
      ADD CONSTRAINT one_leads_form_version_source CHECK (form_version IS NULL OR source = 'website_form');
    GRANT INSERT (form_version) ON one_leads TO one_app;
    GRANT UPDATE (contact_name, contact, need, erased_at, erased_by) ON one_leads TO one_app;

    -- Personal fields change only by erasure: once, to fixed values, and never again afterwards.
    CREATE FUNCTION one_lead_erase() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
    BEGIN
      IF OLD.erased_at IS NOT NULL THEN
        IF NEW.erased_at IS DISTINCT FROM OLD.erased_at OR NEW.erased_by IS DISTINCT FROM OLD.erased_by
           OR NEW.contact IS DISTINCT FROM OLD.contact OR NEW.contact_name IS DISTINCT FROM OLD.contact_name
           OR NEW.need IS DISTINCT FROM OLD.need OR NEW.note <> '' THEN
          RAISE EXCEPTION 'lead is erased' USING ERRCODE = '42501';
        END IF;
        RETURN NEW;
      END IF;
      IF NEW.erased_at IS NOT NULL THEN
        IF NEW.contact <> {ERASED} OR NEW.contact_name <> '' OR NEW.need <> '' OR NEW.note <> '' THEN
          RAISE EXCEPTION 'erasure blanks every personal field' USING ERRCODE = '42501';
        END IF;
        RETURN NEW;
      END IF;
      IF NEW.contact IS DISTINCT FROM OLD.contact OR NEW.contact_name IS DISTINCT FROM OLD.contact_name
         OR NEW.need IS DISTINCT FROM OLD.need OR NEW.erased_by IS NOT NULL THEN
        RAISE EXCEPTION 'contact details change only by erasure' USING ERRCODE = '42501';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER one_leads_erase BEFORE UPDATE ON one_leads FOR EACH ROW EXECUTE FUNCTION one_lead_erase();
    """)


def downgrade():
    op.execute("""
    ALTER TABLE one_leads NO FORCE ROW LEVEL SECURITY;
    ALTER TABLE one_form_versions NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM one_form_versions) OR EXISTS (SELECT 1 FROM one_leads WHERE erased_at IS NOT NULL) THEN
        RAISE EXCEPTION 'form versions or erasures would be lost';
      END IF;
    END $$;
    DROP TRIGGER one_leads_erase ON one_leads;
    DROP FUNCTION one_lead_erase();
    ALTER TABLE one_leads DROP CONSTRAINT one_leads_form_version, DROP COLUMN form_version, DROP COLUMN erased_at,
      DROP COLUMN erased_by;
    DROP TABLE one_form_versions;
    ALTER TABLE one_leads FORCE ROW LEVEL SECURITY;
    """)

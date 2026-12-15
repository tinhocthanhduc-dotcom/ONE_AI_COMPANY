"""ONE-160: Google reviews read by the marketing app come into Customer Care; replies the owner approves go back to the
app, which posts them on Google (DATA-CONTRACT §109).

Founder 15/12/2026 13:51 VN (decision card, "App Marketing giữ kết nối, ONE duyệt"): the marketing app keeps the only
Google Business Profile connection; ONE drafts and the owner approves each reply in ONE; the app posts it.

- `connected_apps.scopes` gains `reviews.write` (the app sends the profile's recent reviews) and `reviews.reply` (the
  app takes replies the owner approved and reports whether Google took them).
- `app_reviews`: one row per Google review an app sent (Google's review id, star rating, masked comment, times, whether
  the business replied and Google's moderation state). The reviewer's name and photo are never received or stored.
- `review_replies`: one row per reply the owner approved. queued -> claimed (the app took it) -> posted | failed, or
  queued -> cancelled (the owner took it back before the app did). At most one live (queued/claimed) row per review.
  The text never changes after approval (hash kept).
"""
from alembic import op

revision = "086_app_reviews"
down_revision = "085_content_plan_oa"
branch_labels = None
depends_on = None

TENANT = "organization_id = NULLIF(current_setting('app.organization_id', true), '')::uuid"
SCOPES_OLD = ("ARRAY['inquiries.read', 'tasks.write', 'results.write', 'briefs.read', 'inquiries.write', "
              "'messages.send', 'content.read', 'reports.read']")
SCOPES_NEW = ("ARRAY['inquiries.read', 'tasks.write', 'results.write', 'briefs.read', 'inquiries.write', "
              "'messages.send', 'content.read', 'reports.read', 'reviews.write', 'reviews.reply']")


def upgrade():
    op.execute(f"""
    ALTER TABLE connected_apps DROP CONSTRAINT connected_apps_scopes_check;
    ALTER TABLE connected_apps ADD CONSTRAINT connected_apps_scopes_check
      CHECK (cardinality(scopes) > 0 AND scopes <@ {SCOPES_NEW});

    CREATE TABLE app_reviews (
      id uuid PRIMARY KEY,
      organization_id uuid NOT NULL REFERENCES organizations(id),
      app_id uuid NOT NULL,
      ext_id varchar(200) NOT NULL CHECK (ext_id ~ '^[A-Za-z0-9_-]{{1,200}}$'),
      location varchar(80) NOT NULL CHECK (location ~ '^accounts/[0-9]{{1,30}}/locations/[0-9]{{1,30}}$'),
      reviewed_at timestamptz NOT NULL,
      rating smallint NOT NULL CHECK (rating BETWEEN 1 AND 5),
      -- Masked when written (e-mail addresses, phone numbers...); the reviewer's name is never received.
      comment varchar(4096),
      replied boolean NOT NULL DEFAULT false,
      replied_at timestamptz,
      reply_state varchar(20) CHECK (reply_state IN ('PENDING', 'APPROVED', 'REJECTED')),
      first_seen_at timestamptz NOT NULL DEFAULT now(),
      synced_at timestamptz NOT NULL DEFAULT now(),
      CHECK (replied OR (replied_at IS NULL AND reply_state IS NULL)),
      UNIQUE (organization_id, id), UNIQUE (organization_id, app_id, ext_id),
      FOREIGN KEY (organization_id, app_id) REFERENCES connected_apps(organization_id, id)
    );
    CREATE INDEX app_reviews_unanswered ON app_reviews (organization_id, replied, reviewed_at DESC);
    REVOKE ALL ON app_reviews FROM PUBLIC, one_app;
    GRANT SELECT, INSERT, UPDATE ON app_reviews TO one_app;
    ALTER TABLE app_reviews ENABLE ROW LEVEL SECURITY;
    ALTER TABLE app_reviews FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON app_reviews USING ({TENANT}) WITH CHECK ({TENANT});

    CREATE TABLE review_replies (
      id uuid PRIMARY KEY,
      organization_id uuid NOT NULL REFERENCES organizations(id),
      review_id uuid NOT NULL,
      app_id uuid NOT NULL,
      body text NOT NULL CHECK (length(body) BETWEEN 1 AND 4000),
      body_hash char(64) NOT NULL CHECK (body_hash ~ '^[0-9a-f]{{64}}$'),
      status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'claimed', 'posted', 'failed', 'cancelled')),
      error varchar(40) CHECK (error ~ '^[a-z0-9_]{{1,40}}$'),
      queued_by uuid NOT NULL,
      queued_at timestamptz NOT NULL DEFAULT now(),
      claimed_at timestamptz,
      done_at timestamptz,
      UNIQUE (organization_id, id),
      FOREIGN KEY (organization_id, review_id) REFERENCES app_reviews(organization_id, id) ON DELETE CASCADE,
      FOREIGN KEY (organization_id, app_id) REFERENCES connected_apps(organization_id, id),
      FOREIGN KEY (organization_id, queued_by) REFERENCES memberships(organization_id, user_id),
      CHECK ((status = 'queued') = (claimed_at IS NULL AND done_at IS NULL) OR status = 'cancelled'),
      CHECK ((status IN ('queued', 'claimed')) = (done_at IS NULL)),
      CHECK (error IS NULL OR status = 'failed')
    );
    CREATE UNIQUE INDEX review_replies_one_live ON review_replies (review_id) WHERE status IN ('queued', 'claimed');
    CREATE INDEX review_replies_app ON review_replies (organization_id, app_id, status, queued_at);
    REVOKE ALL ON review_replies FROM PUBLIC, one_app;
    GRANT SELECT ON review_replies TO one_app;
    GRANT INSERT (id, organization_id, review_id, app_id, body, body_hash, queued_by) ON review_replies TO one_app;
    GRANT UPDATE (status, error, claimed_at, done_at) ON review_replies TO one_app;
    ALTER TABLE review_replies ENABLE ROW LEVEL SECURITY;
    ALTER TABLE review_replies FORCE ROW LEVEL SECURITY;
    CREATE POLICY tenant_isolation ON review_replies USING ({TENANT}) WITH CHECK ({TENANT});

    -- Status moves one way only; the approved text never changes.
    CREATE FUNCTION review_replies_guard() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
    BEGIN
      IF (NEW.id, NEW.organization_id, NEW.review_id, NEW.app_id, NEW.body, NEW.body_hash, NEW.queued_by, NEW.queued_at)
         IS DISTINCT FROM (OLD.id, OLD.organization_id, OLD.review_id, OLD.app_id, OLD.body, OLD.body_hash,
          OLD.queued_by, OLD.queued_at) THEN
        RAISE EXCEPTION 'review reply text is fixed';
      END IF;
      IF OLD.status IN ('posted', 'failed', 'cancelled') THEN
        RAISE EXCEPTION 'review reply is closed';
      END IF;
      IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
           (OLD.status = 'queued' AND NEW.status IN ('claimed', 'cancelled'))
        OR (OLD.status = 'claimed' AND NEW.status IN ('posted', 'failed'))) THEN
        RAISE EXCEPTION 'review reply status % -> % not allowed', OLD.status, NEW.status;
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER review_replies_guard BEFORE UPDATE ON review_replies FOR EACH ROW
      EXECUTE FUNCTION review_replies_guard();
    """)


def downgrade():
    op.execute(f"""
    ALTER TABLE app_reviews NO FORCE ROW LEVEL SECURITY;
    ALTER TABLE connected_apps NO FORCE ROW LEVEL SECURITY;
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM app_reviews) OR EXISTS (SELECT 1 FROM connected_apps WHERE NOT scopes <@ {SCOPES_OLD}) THEN
        RAISE EXCEPTION 'app reviews or reviews.* scopes would be lost';
      END IF;
    END $$;
    ALTER TABLE connected_apps FORCE ROW LEVEL SECURITY;
    DROP TABLE review_replies;
    DROP FUNCTION review_replies_guard();
    DROP TABLE app_reviews;
    ALTER TABLE connected_apps DROP CONSTRAINT connected_apps_scopes_check;
    ALTER TABLE connected_apps ADD CONSTRAINT connected_apps_scopes_check
      CHECK (cardinality(scopes) > 0 AND scopes <@ {SCOPES_OLD});
    """)

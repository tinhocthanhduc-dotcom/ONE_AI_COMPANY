"""ONE-099: match each inquiry with its first order in the sales software (DATA-CONTRACT §79).

- `biz_customers.phone_hash`, `tax_hash`: keyed hashes (match_keys.digest, 32 bytes) of the customer's phone and
  tax code. Sync keeps only these; the numbers themselves never reach ONE (ADR-0003 point 1).
- `inquiries.no_reply` (review #220 I1): the inquiry left "new" without anyone answering (straight to "lost", or
  its first order was found first); `first_reply_at` is then only the closing time and is not counted as an answer.
- `inquiries`: the customer and first order found for it (copied values: a synced row may later disappear), and
  whether the customer had bought before the inquiry (`customer_was_new`). Written once by the worker's matcher.
- `inquiries.counted_new` (review #222 M1): the one inquiry that counts this new customer. A person who called and
  then wrote on Zalo makes two inquiries with the same first order; only the earliest counts, so the monthly report
  (the basis of the fee per new customer) never counts one customer or one order twice. Unique indexes hold it.
"""
from alembic import op

revision = "056_first_orders"
down_revision = "055_inquiries"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    ALTER TABLE biz_customers
      ADD COLUMN phone_hash bytea CHECK (phone_hash IS NULL OR length(phone_hash) = 32),
      ADD COLUMN tax_hash bytea CHECK (tax_hash IS NULL OR length(tax_hash) = 32);
    CREATE INDEX biz_customers_phone_hash ON biz_customers (organization_id, phone_hash) WHERE phone_hash IS NOT NULL;
    CREATE INDEX biz_customers_tax_hash ON biz_customers (organization_id, tax_hash) WHERE tax_hash IS NOT NULL;

    ALTER TABLE inquiries
      ADD COLUMN matched_at timestamptz,
      ADD COLUMN matched_by varchar(10) CHECK (matched_by IS NULL OR matched_by IN ('phone', 'tax_code')),
      ADD COLUMN customer_id uuid,
      ADD COLUMN customer_name varchar(300),
      ADD COLUMN first_order_id uuid,
      ADD COLUMN first_order_at timestamptz,
      ADD COLUMN first_order_minor bigint CHECK (first_order_minor IS NULL OR first_order_minor >= 0),
      ADD COLUMN customer_was_new boolean,
      ADD COLUMN counted_new boolean,
      ADD COLUMN no_reply boolean NOT NULL DEFAULT false,
      ADD CONSTRAINT inquiries_match_complete CHECK ((matched_at IS NULL) = (first_order_at IS NULL)
        AND (matched_at IS NULL) = (customer_was_new IS NULL) AND (matched_at IS NULL) = (matched_by IS NULL)
        AND (matched_at IS NULL) = (counted_new IS NULL)),
      ADD CONSTRAINT inquiries_counted_is_new CHECK (NOT counted_new OR customer_was_new);
    CREATE UNIQUE INDEX inquiries_counted_order ON inquiries (organization_id, first_order_id) WHERE counted_new;
    CREATE UNIQUE INDEX inquiries_counted_customer ON inquiries (organization_id, customer_id) WHERE counted_new;
    CREATE INDEX inquiries_unmatched ON inquiries (organization_id, received_at) WHERE matched_at IS NULL;
    CREATE INDEX inquiries_first_order ON inquiries (organization_id, first_order_at) WHERE matched_at IS NOT NULL;
    GRANT UPDATE (matched_at, matched_by, customer_id, customer_name, first_order_id, first_order_at, first_order_minor,
      customer_was_new, counted_new, no_reply) ON inquiries TO one_app;

    CREATE FUNCTION inquiry_match_once() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,public AS $$
    BEGIN
      IF OLD.matched_at IS NOT NULL AND (NEW.matched_at, NEW.matched_by, NEW.customer_id, NEW.first_order_id,
          NEW.first_order_at, NEW.first_order_minor, NEW.customer_was_new, NEW.counted_new)
          IS DISTINCT FROM (OLD.matched_at, OLD.matched_by, OLD.customer_id, OLD.first_order_id, OLD.first_order_at,
          OLD.first_order_minor, OLD.customer_was_new, OLD.counted_new) THEN
        RAISE EXCEPTION 'first order match is final' USING ERRCODE = '42501';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER inquiries_match_once BEFORE UPDATE ON inquiries FOR EACH ROW EXECUTE FUNCTION inquiry_match_once();
    """)


def downgrade():
    op.execute("""
    DROP TRIGGER inquiries_match_once ON inquiries;
    DROP FUNCTION inquiry_match_once();
    DROP INDEX inquiries_counted_customer;
    DROP INDEX inquiries_counted_order;
    DROP INDEX inquiries_first_order;
    DROP INDEX inquiries_unmatched;
    ALTER TABLE inquiries DROP CONSTRAINT inquiries_counted_is_new,
      DROP CONSTRAINT inquiries_match_complete, DROP COLUMN no_reply, DROP COLUMN counted_new, DROP COLUMN customer_was_new,
      DROP COLUMN first_order_minor, DROP COLUMN first_order_at, DROP COLUMN first_order_id, DROP COLUMN customer_name,
      DROP COLUMN customer_id, DROP COLUMN matched_by, DROP COLUMN matched_at;
    DROP INDEX biz_customers_tax_hash;
    DROP INDEX biz_customers_phone_hash;
    ALTER TABLE biz_customers DROP COLUMN tax_hash, DROP COLUMN phone_hash;
    """)

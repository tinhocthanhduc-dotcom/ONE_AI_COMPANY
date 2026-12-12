"""ONE-124 (issue #266, ONE-123 PR2): make an app API source (thanhduc_api) the primary source, keeping every row's id.

promote_app_source(source) — called by the owner's POST /org/data-sources/{id}/promote inside the tenant transaction:
- the source must be this organization's live, verified thanhduc_api source in compare mode, with no rows of its own;
- the organization's live postgres_ro sources of the same entity (for orders: orders and order_lines) give their rows to
  it: only source_id changes, so inquiries, cases and other references keep pointing at the same rows, and the next
  read updates them in place (external ids are the same by design, DATA-CONTRACT §92);
- those database sources are deleted (secret dropped, like DELETE /org/data-sources/{id}) and the API source switches to
  mode primary. Returns {"replaced": n sources, "rows": n rows moved}.
SECURITY DEFINER because one_app may not write biz_* or data_sources.config; it acts only inside the caller's tenant
(app.organization_id, RLS still applies) and only on these rows.
"""
from alembic import op

revision = "072_promote_app_source"
down_revision = "071_brief_draft_cancel"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(r"""
    CREATE FUNCTION promote_app_source(p_source uuid) RETURNS jsonb
      LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    DECLARE
      v_org uuid := NULLIF(current_setting('app.organization_id', true), '')::uuid;
      v_src record;
      v_old uuid[];
      v_entities text[];
      v_tables text[];
      v_table text;
      v_rows bigint := 0;
      v_n bigint;
    BEGIN
      IF v_org IS NULL THEN
        RAISE EXCEPTION 'promote: no organization' USING ERRCODE = 'P0001';
      END IF;
      SELECT * INTO v_src FROM data_sources WHERE id = p_source AND organization_id = v_org FOR UPDATE;
      IF NOT FOUND OR v_src.deleted_at IS NOT NULL THEN
        RAISE EXCEPTION 'promote: source not found' USING ERRCODE = 'P0002';
      END IF;
      IF v_src.kind <> 'thanhduc_api' OR coalesce(v_src.config->>'mode', 'compare') <> 'compare'
         OR v_src.status <> 'active' OR v_src.verified_at IS NULL THEN
        RAISE EXCEPTION 'promote: source must be an active app API source in compare mode' USING ERRCODE = 'P0001';
      END IF;
      v_entities := CASE WHEN v_src.entity = 'orders' THEN ARRAY['orders', 'order_lines'] ELSE ARRAY[v_src.entity] END;
      v_tables := CASE v_src.entity
        WHEN 'orders' THEN ARRAY['biz_orders', 'biz_order_lines']
        WHEN 'products' THEN ARRAY['biz_products'] WHEN 'customers' THEN ARRAY['biz_customers']
        WHEN 'inventory' THEN ARRAY['biz_inventory'] WHEN 'receivables' THEN ARRAY['biz_receivables']
        WHEN 'quotes' THEN ARRAY['biz_quotes'] WHEN 'receipts' THEN ARRAY['biz_receipts']
        WHEN 'service_tickets' THEN ARRAY['biz_service_tickets'] END;
      SELECT coalesce(array_agg(id ORDER BY id), '{}') INTO v_old FROM (SELECT id FROM data_sources
        WHERE organization_id = v_org AND deleted_at IS NULL AND kind = 'postgres_ro' AND entity = ANY(v_entities)
        ORDER BY id FOR UPDATE) locked;
      FOREACH v_table IN ARRAY v_tables LOOP
        EXECUTE format('SELECT count(*) FROM %I WHERE source_id = $1', v_table) INTO v_n USING p_source;
        IF v_n > 0 THEN
          RAISE EXCEPTION 'promote: the API source already has rows' USING ERRCODE = 'P0001';
        END IF;
        EXECUTE format('UPDATE %I SET source_id = $1 WHERE source_id = ANY($2)', v_table) USING p_source, v_old;
        GET DIAGNOSTICS v_n = ROW_COUNT;
        v_rows := v_rows + v_n;
      END LOOP;
      UPDATE data_sources SET status = 'deleted', deleted_at = now(), updated_at = now(), secret_ciphertext = NULL,
        secret_key_id = NULL WHERE id = ANY(v_old);
      DELETE FROM source_files WHERE source_id = ANY(v_old);
      UPDATE data_sources SET config = jsonb_set(config, '{mode}', '"primary"'), updated_at = now() WHERE id = p_source;
      RETURN jsonb_build_object('replaced', coalesce(array_length(v_old, 1), 0), 'rows', v_rows,
                                'replaced_ids', to_jsonb(v_old));
    END $$;
    REVOKE ALL ON FUNCTION promote_app_source(uuid) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION promote_app_source(uuid) TO one_app;
    """)


def downgrade():
    op.execute("DROP FUNCTION promote_app_source(uuid);")

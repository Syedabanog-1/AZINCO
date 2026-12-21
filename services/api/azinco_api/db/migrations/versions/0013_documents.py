"""Client documents: upload, virus scan, de-duplication (Step 1.2, ADR-0019).

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-18

BS §4.2(4): every upload is virus-scanned before any processing and stored under tenant-scoped
keys; §6.4(2): exact duplicates are detected by hash; §12: encrypted storage, signed time-limited
downloads, immutable records.

* Both object keys must sit under `t/{tenant_id}/` of the row's own tenant (CHECK).
* A document moves once: `pending_upload` -> `clean` | `quarantined` | `rejected`, possibly through
  `scan_failed` (scanner down; the client may try again). A trigger refuses any change to a
  document that has reached a final status, so a quarantined file can never be "un-quarantined".
* `duplicate_of` points to an earlier clean document of the SAME tenant (composite FK).
* The app role may insert, read, and update only the scan-result columns; it can never delete.
"""

from __future__ import annotations

from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels = None
depends_on = None

S = "app"


def upgrade() -> None:
    op.execute(
        f"""
        CREATE TABLE {S}.documents (
            id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id        uuid NOT NULL REFERENCES {S}.tenants(id) ON DELETE RESTRICT,
            purpose          text NOT NULL DEFAULT 'general',
            file_name        text NOT NULL,
            content_type     text NOT NULL,
            size_bytes       bigint NOT NULL,
            declared_sha256  char(64) NOT NULL,
            sha256           char(64) NULL,
            upload_key       text NOT NULL,
            object_key       text NOT NULL,
            object_version   text NULL,
            status           text NOT NULL DEFAULT 'pending_upload',
            reject_reason    text NULL,
            scan_engine      text NULL,
            scan_signature   text NULL,
            scan_detail      text NULL,
            scanned_at       timestamptz NULL,
            duplicate_of     uuid NULL,
            uploaded_by      uuid NOT NULL REFERENCES {S}.users(id) ON DELETE RESTRICT,
            created_at       timestamptz NOT NULL DEFAULT now(),
            upload_expires_at timestamptz NOT NULL,
            completed_at     timestamptz NULL,
            CONSTRAINT uq_documents_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT fk_documents_duplicate_same_tenant FOREIGN KEY (tenant_id, duplicate_of)
                REFERENCES {S}.documents (tenant_id, id) ON DELETE RESTRICT,
            CONSTRAINT ck_documents_purpose CHECK (
                purpose IN ('general', 'kyc', 'opening_balances', 'bookkeeping')),
            CONSTRAINT ck_documents_content_type CHECK (content_type IN (
                'application/pdf', 'image/png', 'image/jpeg', 'image/tiff', 'text/csv',
                'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')),
            CONSTRAINT ck_documents_file_name CHECK (
                length(btrim(file_name)) BETWEEN 1 AND 200
                AND position('/' IN file_name) = 0 AND position(E'\\\\' IN file_name) = 0),
            CONSTRAINT ck_documents_size CHECK (size_bytes > 0),
            CONSTRAINT ck_documents_declared_sha256 CHECK (declared_sha256 ~ '^[0-9a-f]{{64}}$'),
            CONSTRAINT ck_documents_sha256 CHECK (sha256 IS NULL OR sha256 ~ '^[0-9a-f]{{64}}$'),
            CONSTRAINT ck_documents_upload_key_scoped CHECK (
                upload_key = 't/' || tenant_id || '/incoming/' || id),
            CONSTRAINT ck_documents_object_key_scoped CHECK (
                object_key = 't/' || tenant_id || '/documents/' || id),
            CONSTRAINT ck_documents_status CHECK (status IN (
                'pending_upload', 'scan_failed', 'clean', 'quarantined', 'rejected')),
            CONSTRAINT ck_documents_reject_reason CHECK (reject_reason IS NULL OR reject_reason IN (
                'upload_missing', 'size_mismatch', 'hash_mismatch', 'type_mismatch')),
            CONSTRAINT ck_documents_clean_recorded CHECK (status <> 'clean' OR (
                sha256 IS NOT NULL AND sha256 = declared_sha256
                AND scan_engine IS NOT NULL AND scanned_at IS NOT NULL)),
            CONSTRAINT ck_documents_quarantine_recorded CHECK (status <> 'quarantined' OR (
                scan_signature IS NOT NULL AND scan_engine IS NOT NULL
                AND scanned_at IS NOT NULL)),
            CONSTRAINT ck_documents_rejection_recorded CHECK (
                (status = 'rejected') = (reject_reason IS NOT NULL)),
            CONSTRAINT ck_documents_duplicate_only_when_clean CHECK (
                duplicate_of IS NULL OR (status = 'clean' AND duplicate_of <> id))
        )
        """
    )
    op.execute(f"CREATE INDEX ix_documents_tenant_created ON {S}.documents (tenant_id, created_at)")
    op.execute(f"CREATE INDEX ix_documents_tenant_sha256 ON {S}.documents (tenant_id, sha256)")

    op.execute(f"ALTER TABLE {S}.documents ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {S}.documents FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY documents_isolation ON {S}.documents FOR ALL "
        f"USING (tenant_id = {S}.current_tenant_id()) "
        f"WITH CHECK (tenant_id = {S}.current_tenant_id())"
    )

    # A document in a final status never changes again.
    op.execute(
        f"""
        CREATE FUNCTION {S}.documents_final_is_final() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF OLD.status IN ('clean', 'quarantined', 'rejected') THEN
                RAISE EXCEPTION 'document % is %, and cannot change', OLD.id, OLD.status
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END;
        $$
        """
    )
    op.execute(
        f"CREATE TRIGGER trg_documents_final_is_final BEFORE UPDATE ON {S}.documents "
        f"FOR EACH ROW EXECUTE FUNCTION {S}.documents_final_is_final()"
    )

    op.execute(f"GRANT SELECT, INSERT ON {S}.documents TO azinco_app")
    op.execute(
        f"GRANT UPDATE (status, sha256, object_version, reject_reason, scan_engine, "
        f"scan_signature, scan_detail, scanned_at, duplicate_of, completed_at) "
        f"ON {S}.documents TO azinco_app"
    )
    op.execute(f"GRANT SELECT ON {S}.documents TO azinco_worker, azinco_audit, azinco_readonly")


def downgrade() -> None:
    op.execute(f"DROP TABLE {S}.documents")
    op.execute(f"DROP FUNCTION {S}.documents_final_is_final()")

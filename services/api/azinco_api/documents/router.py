"""Client document upload, virus scan and download (Step 1.2, BS §4.2(4), §6.4(2), §12; ADR-0019).

Flow:
1. `POST /documents` (upload permission): the API checks name, type, size and the browser's SHA-256,
   records the document as `pending_upload` and returns a signed POST form for object storage. The
   form fixes the tenant-scoped key, the content type and the exact size, and expires in minutes.
2. The browser posts the file straight to storage (the API never handles file bytes on upload).
3. `POST /documents/{id}/complete`: the API copies the upload to a key only it can write, streams
   that copy through ClamAV while hashing it and checking its first bytes, and records the result:
   `clean`, `quarantined` (virus found), or `rejected` (size, hash or type does not match). If the
   scanner or storage is down the document is `scan_failed`, the answer is 503, and the client may
   call `complete` again. Nothing is ever marked clean without ClamAV's explicit "OK".
4. `POST /documents/{id}/download-link` (read permission): a signed link valid for about a minute,
   only for `clean` documents. Each link issued is audited.

Every mutation writes an audit event in the same transaction. Other tenants' documents are 404.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from azinco_api.audit.writer import record
from azinco_api.auth.deps import (
    ProblemHTTPException,
    csrf_protect,
    get_session_factory,
    get_settings_dep,
    require_tenant_permission,
)
from azinco_api.auth.rbac import Permission
from azinco_api.auth.service import Principal
from azinco_api.core.config import Settings
from azinco_api.core.logging import get_logger
from azinco_api.db.tenancy import tenant_session
from azinco_api.documents.filetypes import (
    ALLOWED,
    FileNameError,
    check_extension,
    clean_file_name,
    content_matches,
)
from azinco_api.documents.scanner import ClamdScanner, ScannerUnavailableError
from azinco_api.documents.storage import (
    DocumentStorage,
    StorageError,
    document_key,
    incoming_key,
)

router = APIRouter(
    prefix="/api/v1/tenants/{tenant_id}/documents",
    tags=["documents"],
    dependencies=[Depends(csrf_protect)],
)

Uploader = Annotated[Principal, Depends(require_tenant_permission(Permission.DOCUMENT_UPLOAD))]
Reader = Annotated[Principal, Depends(require_tenant_permission(Permission.DOCUMENT_READ))]
Factory = Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)]
SettingsDep = Annotated[Settings, Depends(get_settings_dep)]

Purpose = Literal["general", "kyc", "opening_balances", "bookkeeping"]
Status = Literal["pending_upload", "scan_failed", "clean", "quarantined", "rejected"]

_log = get_logger("azinco.documents")


# ---------------------------------------------------------------------------- dependencies
def get_document_storage(request: Request) -> DocumentStorage:
    """Built on first use (boto3 clients are slow to create) and shared by all requests."""
    state = request.app.state
    storage: DocumentStorage | None = getattr(state, "document_storage", None)
    if storage is None:
        storage = DocumentStorage(state.settings)
        state.document_storage = storage
    return storage


def get_scanner(request: Request) -> ClamdScanner:
    scanner: ClamdScanner | None = getattr(request.app.state, "document_scanner", None)
    if scanner is None:
        s: Settings = request.app.state.settings
        scanner = ClamdScanner(s.clamav_host, s.clamav_port, s.clamav_timeout_seconds)
        request.app.state.document_scanner = scanner
    return scanner


StorageDep = Annotated[DocumentStorage, Depends(get_document_storage)]
ScannerDep = Annotated[ClamdScanner, Depends(get_scanner)]


# ---------------------------------------------------------------------------- schemas
class UploadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_name: str = Field(min_length=1, max_length=400)
    content_type: str = Field(min_length=3, max_length=120)
    size_bytes: int = Field(gt=0)
    sha256: str = Field(pattern=r"^[0-9a-fA-F]{64}$", description="SHA-256 computed by the browser")
    purpose: Purpose = "general"


_SELECT = (
    "SELECT id, purpose, file_name, content_type, size_bytes, declared_sha256, sha256, upload_key, "
    "object_key, object_version, status, reject_reason, scan_engine, scan_signature, scanned_at, "
    "duplicate_of, uploaded_by, created_at, upload_expires_at, completed_at FROM app.documents"
)

_REASONS = {
    "upload_missing": "The file never reached storage, or the upload link had expired.",
    "size_mismatch": "The stored file is not the size that was declared.",
    "hash_mismatch": "The stored file's SHA-256 is not the one the browser computed.",
    "type_mismatch": "The file's content is not the type its name and type say.",
}


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _out(r: Any) -> dict[str, Any]:
    return {
        "id": str(r["id"]),
        "file_name": r["file_name"],
        "content_type": r["content_type"],
        "size_bytes": int(r["size_bytes"]),
        "purpose": r["purpose"],
        "status": r["status"],
        "sha256": r["sha256"],
        "reject_reason": r["reject_reason"],
        "reject_message": _REASONS.get(r["reject_reason"]) if r["reject_reason"] else None,
        "scan_signature": r["scan_signature"],
        "scan_engine": r["scan_engine"],
        "scanned_at": _iso(r["scanned_at"]),
        "duplicate_of": str(r["duplicate_of"]) if r["duplicate_of"] else None,
        "uploaded_by": str(r["uploaded_by"]),
        "created_at": r["created_at"].isoformat(),
        "completed_at": _iso(r["completed_at"]),
    }


async def _load(s: AsyncSession, document_id: uuid.UUID, *, lock: bool = False) -> Any:
    sql = _SELECT + " WHERE id = :id" + (" FOR UPDATE" if lock else "")
    row = (await s.execute(text(sql), {"id": document_id})).mappings().first()
    if row is None:
        raise ProblemHTTPException(404, "Not found.", "not_found")
    return row


async def _first_clean_copy(s: AsyncSession, sha256: str, exclude: uuid.UUID | None = None) -> Any:
    return (
        (
            await s.execute(
                text(
                    "SELECT id, file_name, created_at FROM app.documents "
                    "WHERE sha256 = :h AND status = 'clean' AND (CAST(:ex AS uuid) IS NULL "
                    "OR id <> CAST(:ex AS uuid)) ORDER BY created_at, id LIMIT 1"
                ),
                {"h": sha256, "ex": str(exclude) if exclude else None},
            )
        )
        .mappings()
        .first()
    )


# ---------------------------------------------------------------------------- start an upload
@router.post("", status_code=201)
async def start_upload(
    tenant_id: uuid.UUID,
    payload: UploadRequest,
    principal: Uploader,
    factory: Factory,
    settings: SettingsDep,
    storage: StorageDep,
) -> dict[str, Any]:
    if payload.content_type not in ALLOWED:
        allowed = ", ".join(t.label for t in ALLOWED.values())
        raise ProblemHTTPException(
            422, f"This file type is not accepted. Accepted: {allowed}.", "file_type_not_allowed"
        )
    if payload.size_bytes > settings.upload_max_bytes:
        limit_mb = settings.upload_max_bytes // (1024 * 1024)
        raise ProblemHTTPException(
            422, f"The file is larger than the {limit_mb} MB limit.", "file_too_large"
        )
    try:
        name = clean_file_name(payload.file_name)
        check_extension(name, payload.content_type)
    except FileNameError as exc:
        raise ProblemHTTPException(422, str(exc), "file_name_invalid") from exc

    document_id = uuid.uuid4()
    declared = payload.sha256.lower()
    expires = datetime.now(UTC) + timedelta(seconds=settings.upload_url_ttl_seconds)
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        existing = await _first_clean_copy(s, declared)
        await s.execute(
            text(
                "INSERT INTO app.documents (id, tenant_id, purpose, file_name, content_type, "
                "size_bytes, declared_sha256, upload_key, object_key, uploaded_by, "
                "upload_expires_at) VALUES (:id, :t, :p, :n, :ct, :sz, :h, :uk, :ok, :u, :exp)"
            ),
            {
                "id": document_id,
                "t": tenant_id,
                "p": payload.purpose,
                "n": name,
                "ct": payload.content_type,
                "sz": payload.size_bytes,
                "h": declared,
                "uk": incoming_key(tenant_id, document_id),
                "ok": document_key(tenant_id, document_id),
                "u": principal.user_id,
                "exp": expires,
            },
        )
        await record(
            s,
            "document.upload_started",
            actor_id=principal.user_id,
            tenant_id=tenant_id,
            resource_type="document",
            resource_id=document_id,
            details={
                "content_type": payload.content_type,
                "size_bytes": payload.size_bytes,
                "purpose": payload.purpose,
                "declared_sha256": declared,
            },
        )
        row = await _load(s, document_id)
    form = storage.upload_form(
        incoming_key(tenant_id, document_id),
        payload.content_type,
        payload.size_bytes,
        settings.upload_url_ttl_seconds,
    )
    return {
        "document": _out(row),
        "upload": {**form, "expires_at": expires.isoformat()},
        "possible_duplicate_of": (
            {
                "id": str(existing["id"]),
                "file_name": existing["file_name"],
                "uploaded_at": existing["created_at"].isoformat(),
            }
            if existing
            else None
        ),
    }


# ---------------------------------------------------------------------------- scan
@dataclass(frozen=True, slots=True)
class _Outcome:
    status: Status
    reason: str | None = None
    sha256: str | None = None
    version: str | None = None
    engine: str | None = None
    signature: str | None = None
    detail: str | None = None


def _scan(storage: DocumentStorage, scanner: ClamdScanner, row: Any) -> _Outcome:
    """Blocking I/O (storage + clamd); runs in a worker thread. Never raises for bad files."""
    version: str | None = row["object_version"]
    try:
        uploaded = storage.size_of(row["upload_key"])
        if uploaded is not None:
            if uploaded != row["size_bytes"]:
                return _Outcome("rejected", reason="size_mismatch")
            version = storage.promote(row["upload_key"], row["object_key"], row["content_type"])
        elif storage.size_of(row["object_key"]) is None:
            # Neither the upload nor an earlier copy (a retry after scan_failed) exists.
            return _Outcome("rejected", reason="upload_missing")
        result = scanner.scan(storage.chunks(row["object_key"], version))
    except ScannerUnavailableError as exc:
        return _Outcome("scan_failed", version=version, detail=str(exc))
    except StorageError as exc:
        return _Outcome("scan_failed", version=version, detail=str(exc))

    common = {"sha256": result.sha256, "version": version, "engine": result.engine}
    if result.verdict == "infected":
        return _Outcome("quarantined", signature=result.signature, **common)
    if result.verdict == "error":
        return _Outcome("scan_failed", detail=result.detail, **common)
    if result.size != row["size_bytes"]:
        return _Outcome("rejected", reason="size_mismatch", **common)
    if result.sha256 != row["declared_sha256"]:
        return _Outcome("rejected", reason="hash_mismatch", **common)
    if not content_matches(row["content_type"], result.head):
        return _Outcome("rejected", reason="type_mismatch", **common)
    return _Outcome("clean", **common)


@router.post("/{document_id}/complete")
async def complete_upload(
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    principal: Uploader,
    factory: Factory,
    storage: StorageDep,
    scanner: ScannerDep,
) -> dict[str, Any]:
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        row = await _load(s, document_id, lock=True)
        if row["status"] not in ("pending_upload", "scan_failed"):
            raise ProblemHTTPException(
                409, "This upload has already been checked.", "document_already_processed"
            )
        outcome = await asyncio.to_thread(_scan, storage, scanner, row)
        duplicate = None
        if outcome.status == "clean" and outcome.sha256:
            first = await _first_clean_copy(s, outcome.sha256, exclude=document_id)
            duplicate = first["id"] if first else None
        final = outcome.status != "scan_failed"
        await s.execute(
            text(
                "UPDATE app.documents SET status = :st, reject_reason = :rr, sha256 = :h, "
                "object_version = :v, scan_engine = :eng, scan_signature = :sig, "
                "scan_detail = :det, scanned_at = CASE WHEN :scanned THEN now() END, "
                "duplicate_of = :dup, completed_at = CASE WHEN :final THEN now() END "
                "WHERE id = :id"
            ),
            {
                "st": outcome.status,
                "rr": outcome.reason,
                "h": outcome.sha256,
                "v": outcome.version,
                "eng": outcome.engine,
                "sig": outcome.signature,
                "det": outcome.detail,
                "scanned": outcome.engine is not None,
                "dup": duplicate,
                "final": final,
                "id": document_id,
            },
        )
        await record(
            s,
            "document.scanned",
            actor_id=principal.user_id,
            tenant_id=tenant_id,
            resource_type="document",
            resource_id=document_id,
            details={
                "outcome": outcome.status,
                "reason": outcome.reason,
                "signature": outcome.signature,
                "engine": outcome.engine,
                "sha256": outcome.sha256,
                "duplicate_of": str(duplicate) if duplicate else None,
            },
        )
        row = await _load(s, document_id)
    if outcome.status == "quarantined":
        _log.warning(
            "document.quarantined",
            tenant_id=str(tenant_id),
            document_id=str(document_id),
            signature=outcome.signature,
        )
    if outcome.status == "scan_failed":
        _log.error("document.scan_failed", document_id=str(document_id), detail=outcome.detail)
        raise ProblemHTTPException(
            503,
            "The virus scan is not available right now. The file is kept; try again shortly.",
            "scan_unavailable",
        )
    return _out(row)


# ---------------------------------------------------------------------------- read
@router.get("")
async def list_documents(
    tenant_id: uuid.UUID,
    principal: Reader,
    factory: Factory,
    status: Status | None = None,
    purpose: Purpose | None = None,
) -> dict[str, Any]:
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        rows = (
            (
                await s.execute(
                    text(
                        _SELECT + " WHERE (CAST(:st AS text) IS NULL OR status = :st) "
                        "AND (CAST(:p AS text) IS NULL OR purpose = :p) "
                        "ORDER BY created_at DESC, id LIMIT 200"
                    ),
                    {"st": status, "p": purpose},
                )
            )
            .mappings()
            .all()
        )
    return {"count": len(rows), "documents": [_out(r) for r in rows]}


@router.get("/{document_id}")
async def get_document(
    tenant_id: uuid.UUID, document_id: uuid.UUID, principal: Reader, factory: Factory
) -> dict[str, Any]:
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        return _out(await _load(s, document_id))


@router.post("/{document_id}/download-link")
async def download_link(
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    principal: Reader,
    factory: Factory,
    settings: SettingsDep,
    storage: StorageDep,
) -> dict[str, Any]:
    ttl = settings.download_url_ttl_seconds
    async with tenant_session(factory, tenant_id, principal.user_id) as s:
        row = await _load(s, document_id)
        if row["status"] != "clean":
            raise ProblemHTTPException(
                409,
                "Only files that passed the virus scan can be downloaded.",
                "document_not_downloadable",
            )
        await record(
            s,
            "document.download_link_issued",
            actor_id=principal.user_id,
            tenant_id=tenant_id,
            resource_type="document",
            resource_id=document_id,
            details={"ttl_seconds": ttl},
        )
    url = storage.download_url(
        row["object_key"], row["object_version"], row["file_name"], row["content_type"], ttl
    )
    return {
        "url": url,
        "expires_at": (datetime.now(UTC) + timedelta(seconds=ttl)).isoformat(),
    }

"""Document upload end to end: API + PostgreSQL + object storage + ClamAV (Step 1.2).

Done-when (Phase 1 plan, Step 1.2): EICAR test file quarantined; cross-tenant access refused;
expired link refused; size and type limits enforced. Synthetic files only.

Needs the Docker stack: `AZINCO_INTEGRATION_STORAGE=1` (set in the api-test container).
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import time
import uuid
from collections.abc import Iterator
from typing import Any

import asyncpg
import httpx
import httpx2
import pytest
from fastapi.testclient import TestClient

from azinco_api.documents.storage import DocumentStorage, document_key
from azinco_api.main import create_app
from tests.db_helpers import DB_INTEGRATION, connect, create_tenant, create_user, set_context
from tests.ledger_fakes import FakeLedger
from tests.test_onboarding import _csrf
from tests.test_onboarding_entity import _onboarded, _settings

pytestmark = [
    pytest.mark.integration,
    DB_INTEGRATION,
    pytest.mark.skipif(
        os.environ.get("AZINCO_INTEGRATION_STORAGE") != "1",
        reason="needs object storage and ClamAV (set AZINCO_INTEGRATION_STORAGE=1)",
    ),
]

PDF_CT = "application/pdf"
CSV_CT = "text/csv"


def _eicar() -> bytes:
    # The standard anti-virus test string (harmless by design), assembled so this file itself is
    # not flagged by scanners.
    parts = ["X5O!P%@AP[4\\PZX54(P^)7CC)7}$", "EICAR-STANDARD-", "ANTIVIRUS-TEST-FILE!$H+H*"]
    return "".join(parts).encode()


def _pdf(label: str = "") -> bytes:
    marker = (label or uuid.uuid4().hex).encode()
    return b"%PDF-1.4\n% Synthetic test invoice " + marker + b"\n1 0 obj << >> endobj\n%%EOF\n"


def _app() -> TestClient:
    return TestClient(create_app(_settings(), readiness_checks=[], ledger_client=FakeLedger()))


@pytest.fixture
def owner() -> Iterator[tuple[TestClient, str]]:
    with _app() as c:
        yield c, _onboarded(c, sign=False, select=False)


def _base(tenant_id: str) -> str:
    return f"/api/v1/tenants/{tenant_id}/documents"


def _start(
    c: TestClient,
    tenant_id: str,
    data: bytes,
    name: str = "invoice.pdf",
    content_type: str = PDF_CT,
    **overrides: Any,
) -> httpx2.Response:
    body: dict[str, Any] = {
        "file_name": name,
        "content_type": content_type,
        "size_bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "purpose": "bookkeeping",
    }
    body.update(overrides)
    resp: httpx2.Response = c.post(_base(tenant_id), headers=_csrf(c), json=body)
    return resp


def _send(upload: dict[str, Any], data: bytes, content_type: str) -> httpx.Response:
    """What the browser does: post the signed form, file last, straight to storage."""
    return httpx.post(
        upload["url"], data=upload["fields"], files={"file": ("f", data, content_type)}, timeout=30
    )


def _complete(c: TestClient, tenant_id: str, document_id: str) -> httpx2.Response:
    resp: httpx2.Response = c.post(f"{_base(tenant_id)}/{document_id}/complete", headers=_csrf(c))
    return resp


def _upload(
    c: TestClient,
    tenant_id: str,
    data: bytes,
    name: str = "invoice.pdf",
    content_type: str = PDF_CT,
) -> dict[str, Any]:
    started = _start(c, tenant_id, data, name, content_type)
    assert started.status_code == 201, started.text
    sent = _send(started.json()["upload"], data, content_type)
    assert sent.status_code in (200, 201, 204), sent.text
    done = _complete(c, tenant_id, started.json()["document"]["id"])
    assert done.status_code == 200, done.text
    result: dict[str, Any] = done.json()
    return result


def _link(c: TestClient, tenant_id: str, document_id: str) -> httpx2.Response:
    resp: httpx2.Response = c.post(
        f"{_base(tenant_id)}/{document_id}/download-link", headers=_csrf(c)
    )
    return resp


# ---------------------------------------------------------------------------- happy path
def test_clean_upload_is_scanned_hashed_and_downloadable(owner: tuple[TestClient, str]) -> None:
    c, tid = owner
    data = _pdf()
    started = _start(c, tid, data, name="Bank statement May 2026.pdf")
    assert started.status_code == 201, started.text
    body = started.json()
    assert body["document"]["status"] == "pending_upload"
    assert body["possible_duplicate_of"] is None
    assert f"t/{tid}/incoming/" in str(body["upload"]["fields"]["key"])

    assert _send(body["upload"], data, PDF_CT).status_code in (200, 201, 204)
    doc = _complete(c, tid, body["document"]["id"]).json()
    assert doc["status"] == "clean"
    assert doc["sha256"] == hashlib.sha256(data).hexdigest()
    assert doc["scan_engine"].startswith("ClamAV")
    assert doc["scanned_at"] and doc["completed_at"]

    listed = c.get(_base(tid)).json()
    assert [d["id"] for d in listed["documents"]] == [doc["id"]]

    link = _link(c, tid, doc["id"])
    assert link.status_code == 200, link.text
    got = httpx.get(link.json()["url"], timeout=30)
    assert got.status_code == 200
    assert got.content == data
    assert got.headers["content-disposition"].startswith("attachment;")
    assert got.headers["content-type"] == PDF_CT


# ---------------------------------------------------------------------------- virus
def test_eicar_test_file_is_quarantined_and_never_downloadable(
    owner: tuple[TestClient, str],
) -> None:
    c, tid = owner
    doc = _upload(c, tid, _eicar(), name="eicar.csv", content_type=CSV_CT)
    assert doc["status"] == "quarantined"
    assert "eicar" in (doc["scan_signature"] or "").lower()

    refused = _link(c, tid, doc["id"])
    assert refused.status_code == 409
    assert refused.json()["code"] == "document_not_downloadable"
    again = _complete(c, tid, doc["id"])
    assert again.status_code == 409
    assert again.json()["code"] == "document_already_processed"


# ---------------------------------------------------------------------------- tenant isolation
def test_another_tenant_cannot_see_or_link_a_document(owner: tuple[TestClient, str]) -> None:
    c, tid = owner
    doc = _upload(c, tid, _pdf())
    with _app() as other:
        other_tid = _onboarded(other, sign=False, select=False)
        # Through its own tenant: the row is invisible (RLS) -> 404.
        assert other.get(f"{_base(other_tid)}/{doc['id']}").status_code == 404
        assert _link(other, other_tid, doc["id"]).status_code == 404
        assert _complete(other, other_tid, doc["id"]).status_code == 404
        # Through the owner's tenant: no membership -> 404, not 403.
        assert other.get(f"{_base(tid)}/{doc['id']}").status_code == 404
        assert _link(other, tid, doc["id"]).status_code == 404
        assert other.get(_base(other_tid)).json()["count"] == 0


def test_unauthenticated_requests_are_refused(owner: tuple[TestClient, str]) -> None:
    _, tid = owner
    with _app() as anon:
        assert anon.get(_base(tid)).status_code == 401


# ---------------------------------------------------------------------------- signed links
def test_expired_download_link_is_refused_by_storage(owner: tuple[TestClient, str]) -> None:
    c, tid = owner
    data = _pdf()
    doc = _upload(c, tid, data)
    storage = DocumentStorage(_settings())
    key = document_key(uuid.UUID(tid), uuid.UUID(doc["id"]))
    url = storage.download_url(key, None, doc["file_name"], PDF_CT, ttl=1)
    time.sleep(2.5)
    assert httpx.get(url, timeout=30).status_code == 403


def test_upload_form_accepts_only_the_declared_size(owner: tuple[TestClient, str]) -> None:
    c, tid = owner
    data = _pdf()
    started = _start(c, tid, data)
    bigger = data + b"%padding"
    refused = _send(started.json()["upload"], bigger, PDF_CT)
    assert refused.status_code in (400, 403), refused.text
    done = _complete(c, tid, started.json()["document"]["id"]).json()
    assert done["status"] == "rejected"
    assert done["reject_reason"] == "upload_missing"


def test_upload_form_cannot_replace_the_scanned_file(owner: tuple[TestClient, str]) -> None:
    c, tid = owner
    data = _pdf("original-0001")
    started = _start(c, tid, data)
    upload = started.json()["upload"]
    assert _send(upload, data, PDF_CT).status_code in (200, 201, 204)
    doc = _complete(c, tid, started.json()["document"]["id"]).json()
    assert doc["status"] == "clean"
    # The form is still within its lifetime; re-using it writes only the incoming key.
    swapped = _pdf("swapped--0002")
    assert len(swapped) == len(data)
    _send(upload, swapped, PDF_CT)
    got = httpx.get(_link(c, tid, doc["id"]).json()["url"], timeout=30)
    assert got.content == data


# ---------------------------------------------------------------------------- integrity checks
def test_hash_mismatch_is_rejected(owner: tuple[TestClient, str]) -> None:
    c, tid = owner
    data, other = _pdf("aaaa-1111"), _pdf("bbbb-2222")
    started = _start(c, tid, data, sha256=hashlib.sha256(other).hexdigest())
    _send(started.json()["upload"], data, PDF_CT)
    done = _complete(c, tid, started.json()["document"]["id"]).json()
    assert done["status"] == "rejected"
    assert done["reject_reason"] == "hash_mismatch"
    assert _link(c, tid, done["id"]).status_code == 409


def test_content_that_is_not_the_declared_type_is_rejected(owner: tuple[TestClient, str]) -> None:
    c, tid = owner
    png = b"\x89PNG\r\n\x1a\n" + uuid.uuid4().bytes * 4
    done = _upload(c, tid, png, name="statement.pdf", content_type=PDF_CT)
    assert done["status"] == "rejected"
    assert done["reject_reason"] == "type_mismatch"


def test_exact_duplicate_is_linked_to_the_first_copy(owner: tuple[TestClient, str]) -> None:
    c, tid = owner
    data = _pdf()
    first = _upload(c, tid, data, name="june.pdf")
    started = _start(c, tid, data, name="june (1).pdf")
    assert started.json()["possible_duplicate_of"]["id"] == first["id"]
    _send(started.json()["upload"], data, PDF_CT)
    second = _complete(c, tid, started.json()["document"]["id"]).json()
    assert second["status"] == "clean"
    assert second["duplicate_of"] == first["id"]


# ---------------------------------------------------------------------------- limits
def test_type_size_and_name_limits(owner: tuple[TestClient, str]) -> None:
    c, tid = owner
    data = _pdf()
    too_big = _start(c, tid, data, size_bytes=200 * 1024 * 1024)
    assert too_big.status_code == 422 and too_big.json()["code"] == "file_too_large"
    exe = _start(c, tid, b"MZ" * 10, name="setup.exe", content_type="application/x-msdownload")
    assert exe.status_code == 422 and exe.json()["code"] == "file_type_not_allowed"
    wrong_ext = _start(c, tid, data, name="invoice.png")
    assert wrong_ext.status_code == 422 and wrong_ext.json()["code"] == "file_name_invalid"
    path = _start(c, tid, data, name="../../etc/passwd.pdf")
    assert path.status_code == 201
    assert path.json()["document"]["file_name"] == "passwd.pdf"
    bad_hash = _start(c, tid, data, sha256="not-a-hash")
    assert bad_hash.status_code == 422


# ---------------------------------------------------------------------------- database rules
async def _db_rules() -> None:
    conn: asyncpg.Connection = await connect()
    tx = conn.transaction()
    await tx.start()
    try:
        tid = await create_tenant(conn, "Synthetic Document Traders")
        uid = await create_user(conn, f"docs-{uuid.uuid4().hex[:8]}@example.test", tid)
        await set_context(conn, tid, uid)
        doc = uuid.uuid4()
        sql = (
            "INSERT INTO app.documents (id, tenant_id, file_name, content_type, size_bytes, "
            "declared_sha256, upload_key, object_key, uploaded_by, upload_expires_at) "
            "VALUES ($1, $2, 'a.pdf', 'application/pdf', 10, $3, $4, $5, $6, now())"
        )
        h = "a" * 64
        # A key outside the tenant's own prefix is refused.
        other = uuid.uuid4()
        with pytest.raises(asyncpg.CheckViolationError):
            async with conn.transaction():
                await conn.execute(
                    sql, doc, tid, h, f"t/{other}/incoming/{doc}", f"t/{tid}/documents/{doc}", uid
                )
        await conn.execute(
            sql, doc, tid, h, f"t/{tid}/incoming/{doc}", f"t/{tid}/documents/{doc}", uid
        )
        # Clean needs the scan recorded and the hash to match.
        with pytest.raises(asyncpg.CheckViolationError):
            async with conn.transaction():
                await conn.execute("UPDATE app.documents SET status = 'clean' WHERE id = $1", doc)
        await conn.execute(
            "UPDATE app.documents SET status = 'quarantined', scan_signature = 'Eicar', "
            "scan_engine = 'ClamAV', scanned_at = now() WHERE id = $1",
            doc,
        )
        # A quarantined document can never be released.
        with pytest.raises(asyncpg.CheckViolationError):
            async with conn.transaction():
                await conn.execute(
                    "UPDATE app.documents SET status = 'clean', sha256 = declared_sha256 "
                    "WHERE id = $1",
                    doc,
                )
        # The app role cannot delete documents or change who uploaded them.
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            async with conn.transaction():
                await conn.execute("DELETE FROM app.documents WHERE id = $1", doc)
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            async with conn.transaction():
                await conn.execute(
                    "UPDATE app.documents SET file_name = 'b.pdf' WHERE id = $1", doc
                )
    finally:
        await tx.rollback()
        await conn.close()


def test_database_enforces_scoped_keys_and_final_statuses() -> None:
    asyncio.run(_db_rules())

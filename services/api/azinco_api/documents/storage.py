"""Object storage for client documents (S3 API; MinIO locally [MOCK], managed S3 + KMS later).

Keys are tenant-scoped (FR-DOC-05): every object of a tenant lives under `t/{tenant_id}/`, and the
database refuses a row whose keys point anywhere else (migration 0013).

Two prefixes per document (ADR-0019):
* `t/{tenant}/incoming/{document}` - the only key a browser can write, through a signed POST form
  that fixes the key, the content type and the exact size, and expires after a few minutes;
* `t/{tenant}/documents/{document}` - written only by the API, by a server-side copy, before the
  scan. The scan reads this copy, so a client who re-uses the upload form after "complete" cannot
  swap the file that was scanned. Downloads are signed for this key only.

Signed links are made for the public endpoint (what the browser can reach); everything else uses
the internal endpoint. Signing needs no network call.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from azinco_api.core.config import Settings

if TYPE_CHECKING:
    from mypy_boto3_s3.client import S3Client

_CHUNK = 64 * 1024


def incoming_key(tenant_id: uuid.UUID, document_id: uuid.UUID) -> str:
    return f"t/{tenant_id}/incoming/{document_id}"


def document_key(tenant_id: uuid.UUID, document_id: uuid.UUID) -> str:
    return f"t/{tenant_id}/documents/{document_id}"


def content_disposition(file_name: str) -> str:
    """`attachment` with an ASCII fallback and the exact UTF-8 name (RFC 6266 / RFC 5987)."""
    fallback = "".join(ch if 32 <= ord(ch) < 127 and ch not in '"\\;' else "_" for ch in file_name)
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(file_name, safe='')}"


class StorageError(Exception):
    """Object storage refused or failed an operation."""


class DocumentStorage:
    def __init__(self, settings: Settings) -> None:
        self._bucket = settings.s3_bucket_documents
        self._sse = settings.s3_sse
        self._kms_key = settings.s3_sse_kms_key_id
        self._internal = self._client(settings, settings.s3_endpoint)
        self._public = self._client(settings, settings.s3_public_endpoint or settings.s3_endpoint)

    @staticmethod
    def _client(settings: Settings, endpoint: str) -> S3Client:
        return boto3.client(
            "s3",
            endpoint_url=endpoint,
            region_name=settings.s3_region,
            aws_access_key_id=settings.s3_access_key.get_secret_value(),
            aws_secret_access_key=settings.s3_secret_key.get_secret_value(),
            config=Config(
                signature_version="s3v4",
                connect_timeout=10,
                read_timeout=60,
                retries={"max_attempts": 2},
                s3={"addressing_style": "path"},
            ),
        )

    # ------------------------------------------------------------------ signed links
    def upload_form(self, key: str, content_type: str, size: int, ttl: int) -> dict[str, Any]:
        """A signed POST form: this key, this content type, exactly `size` bytes, `ttl` seconds."""
        form = self._public.generate_presigned_post(
            Bucket=self._bucket,
            Key=key,
            Fields={"Content-Type": content_type},
            Conditions=[{"Content-Type": content_type}, ["content-length-range", size, size]],
            ExpiresIn=ttl,
        )
        return {"url": form["url"], "fields": form["fields"]}

    def download_url(
        self, key: str, version_id: str | None, file_name: str, content_type: str, ttl: int
    ) -> str:
        params: dict[str, Any] = {
            "Bucket": self._bucket,
            "Key": key,
            "ResponseContentDisposition": content_disposition(file_name),
            "ResponseContentType": content_type,
        }
        if version_id:
            params["VersionId"] = version_id
        return self._public.generate_presigned_url("get_object", Params=params, ExpiresIn=ttl)

    # ------------------------------------------------------------------ server-side operations
    def size_of(self, key: str) -> int | None:
        """Object size in bytes, or None when there is no object."""
        try:
            head = self._internal.head_object(Bucket=self._bucket, Key=key)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
                return None
            raise StorageError("storage refused HEAD") from exc
        return int(head["ContentLength"])

    def promote(self, source: str, target: str, content_type: str) -> str | None:
        """Copy the upload to the API-only key (encrypted when configured), then remove every
        version of the upload. Returns the version id of the stored copy (None if unversioned)."""
        extra: dict[str, Any] = {}
        if self._sse:
            extra["ServerSideEncryption"] = self._sse
            if self._sse == "aws:kms" and self._kms_key:
                extra["SSEKMSKeyId"] = self._kms_key
        try:
            copied = self._internal.copy_object(
                Bucket=self._bucket,
                Key=target,
                CopySource={"Bucket": self._bucket, "Key": source},
                ContentType=content_type,
                MetadataDirective="REPLACE",
                **extra,
            )
            self._remove_all_versions(source)
        except ClientError as exc:
            raise StorageError("storage refused the copy") from exc
        version = copied.get("VersionId")
        return version if version and version != "null" else None

    def _remove_all_versions(self, key: str) -> None:
        listed = self._internal.list_object_versions(Bucket=self._bucket, Prefix=key)
        entries = [*listed.get("Versions", []), *listed.get("DeleteMarkers", [])]
        found = False
        for item in entries:
            if item.get("Key") != key:
                continue
            found = True
            version = item.get("VersionId")
            if version and version != "null":
                self._internal.delete_object(Bucket=self._bucket, Key=key, VersionId=version)
            else:
                self._internal.delete_object(Bucket=self._bucket, Key=key)
        if not found:
            self._internal.delete_object(Bucket=self._bucket, Key=key)

    def chunks(self, key: str, version_id: str | None) -> Iterator[bytes]:
        """Stream one stored object in chunks (never the whole file in memory)."""
        params: dict[str, Any] = {"Bucket": self._bucket, "Key": key}
        if version_id:
            params["VersionId"] = version_id
        try:
            body = self._internal.get_object(**params)["Body"]
        except ClientError as exc:
            raise StorageError("storage refused GET") from exc
        try:
            yield from body.iter_chunks(_CHUNK)
        finally:
            body.close()

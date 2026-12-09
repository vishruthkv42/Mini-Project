"""Supabase Storage access and uploaded-document validation."""

import io
import os
import zipfile
from typing import Any

from supabase import Client, create_client
from supabase.lib.client_options import ClientOptions

DEFAULT_STORAGE_BUCKET = "expert-decision-documents"
SIGNED_URL_TTL_SECONDS = 300

DOCUMENT_TYPES = {
    "pdf": ("application/pdf",),
    "docx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document",),
    "xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",),
    "txt": ("text/plain",),
    "png": ("image/png",),
    "jpg": ("image/jpeg",),
    "jpeg": ("image/jpeg",),
}


class StorageError(RuntimeError):
    """Base error for storage configuration or provider failures."""


class StorageNotConfiguredError(StorageError):
    """Raised when cloud storage credentials have not been provided."""


class StorageUnavailableError(StorageError):
    """Raised when the configured cloud storage provider cannot be reached."""


def validate_document_content(filename: str, content: bytes, max_bytes: int) -> str:
    """Validate file extension and content signature; return trusted MIME type."""

    extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if extension not in DOCUMENT_TYPES:
        raise ValueError("Unsupported file type. Allowed: PDF, DOCX, XLSX, TXT, PNG, JPG, JPEG.")
    if len(content) > max_bytes:
        raise OverflowError("File exceeds the configured upload size limit.")
    if not content:
        raise ValueError("The selected file is empty.")

    if extension == "pdf" and not content.startswith(b"%PDF-"):
        raise ValueError("The file contents do not match a PDF document.")
    if extension == "png" and not content.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("The file contents do not match a PNG image.")
    if extension in {"jpg", "jpeg"} and not content.startswith(b"\xff\xd8\xff"):
        raise ValueError("The file contents do not match a JPEG image.")
    if extension in {"docx", "xlsx"}:
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                names = set(archive.namelist())
                required = "word/document.xml" if extension == "docx" else "xl/workbook.xml"
                expanded_size = sum(item.file_size for item in archive.infolist())
                if required not in names or expanded_size > max_bytes * 20:
                    raise ValueError
        except (OSError, zipfile.BadZipFile, ValueError) as exc:
            raise ValueError(f"The file contents do not match a {extension.upper()} document.") from exc
    if extension == "txt":
        try:
            decoded = content.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ValueError("Text documents must be UTF-8 encoded.") from exc
        if "\x00" in decoded:
            raise ValueError("The file contents do not match a text document.")

    return DOCUMENT_TYPES[extension][0]


def _value(item: Any, key: str) -> Any:
    if isinstance(item, dict):
        return item.get(key)
    return getattr(item, key, None)


class SupabaseStorageService:
    """Small server-side wrapper around the official Supabase Python SDK."""

    def __init__(
        self,
        client: Client,
        bucket_name: str = DEFAULT_STORAGE_BUCKET,
        max_upload_bytes: int = 10 * 1024 * 1024,
    ) -> None:
        self.client = client
        self.bucket_name = bucket_name
        self.max_upload_bytes = max_upload_bytes
        self._bucket_ready = False

    @classmethod
    def from_environment(cls) -> "SupabaseStorageService":
        url = (os.getenv("SUPABASE_URL") or "").strip()
        key = (os.getenv("SUPABASE_SERVICE_ROLE_KEY") or "").strip()
        bucket = (os.getenv("SUPABASE_STORAGE_BUCKET") or DEFAULT_STORAGE_BUCKET).strip()
        try:
            max_bytes = int(os.getenv("MAX_UPLOAD_BYTES", str(10 * 1024 * 1024)))
        except ValueError as exc:
            raise StorageNotConfiguredError("MAX_UPLOAD_BYTES must be an integer.") from exc

        if not url or not key:
            raise StorageNotConfiguredError("Supabase Storage is not configured.")
        if not bucket or "/" in bucket or "\\" in bucket:
            raise StorageNotConfiguredError("SUPABASE_STORAGE_BUCKET is invalid.")
        if max_bytes <= 0:
            raise StorageNotConfiguredError("MAX_UPLOAD_BYTES must be greater than zero.")

        try:
            client = create_client(
                url,
                key,
                options=ClientOptions(auto_refresh_token=False, persist_session=False),
            )
        except Exception as exc:  # noqa: BLE001 - SDK can raise several configuration errors
            raise StorageUnavailableError("Could not initialize Supabase Storage.") from exc

        return cls(client, bucket, max_bytes)

    def ensure_private_bucket(self, force_check: bool = False) -> None:
        if self._bucket_ready and not force_check:
            return

        try:
            response = self.client.storage.list_buckets()
            data = _value(response, "data")
            buckets = data if data is not None else response or []
            bucket = next(
                (
                    item
                    for item in buckets
                    if _value(item, "id") == self.bucket_name
                    or _value(item, "name") == self.bucket_name
                ),
                None,
            )

            options = {
                "public": False,
                "file_size_limit": self.max_upload_bytes,
                "allowed_mime_types": sorted(
                    {mime for types in DOCUMENT_TYPES.values() for mime in types}
                ),
            }
            if bucket is None:
                self.client.storage.create_bucket(self.bucket_name, options)
            elif _value(bucket, "public") is True:
                self.client.storage.update_bucket(self.bucket_name, options)

            self._bucket_ready = True
        except Exception as exc:  # noqa: BLE001 - normalize SDK/network failures
            self._bucket_ready = False
            raise StorageUnavailableError("Supabase Storage is unavailable or the bucket could not be configured.") from exc

    def upload(self, object_path: str, content: bytes, content_type: str) -> None:
        self.ensure_private_bucket()
        try:
            self.client.storage.from_(self.bucket_name).upload(
                object_path,
                content,
                file_options={
                    "content-type": content_type,
                    "upsert": "false",
                    "cache-control": "3600",
                },
            )
        except Exception as exc:  # noqa: BLE001 - normalize SDK/network failures
            raise StorageUnavailableError("Cloud document upload failed.") from exc

    def create_signed_url(
        self,
        object_path: str,
        expires_in: int = SIGNED_URL_TTL_SECONDS,
        download_filename: str | None = None,
    ) -> str:
        self.ensure_private_bucket()
        try:
            bucket = self.client.storage.from_(self.bucket_name)
            if download_filename:
                response = bucket.create_signed_url(
                    object_path, expires_in, {"download": download_filename}
                )
            else:
                response = bucket.create_signed_url(object_path, expires_in)
            signed_url = _value(response, "signedURL") or _value(response, "signedUrl")
            if not signed_url:
                raise ValueError("Supabase returned no signed URL.")
            return signed_url
        except Exception as exc:  # noqa: BLE001 - normalize SDK/network failures
            raise StorageUnavailableError("Could not create a temporary document link.") from exc

    def list_decision_objects(self, decision_id: int) -> list[dict[str, Any]]:
        self.ensure_private_bucket()
        try:
            response = self.client.storage.from_(self.bucket_name).list(
                f"decisions/{decision_id}", {"limit": 1000, "offset": 0}
            )
            data = _value(response, "data")
            return data if data is not None else response or []
        except Exception as exc:  # noqa: BLE001 - normalize SDK/network failures
            raise StorageUnavailableError("Could not list cloud documents.") from exc

    def delete(self, object_path: str) -> None:
        self.ensure_private_bucket()
        try:
            self.client.storage.from_(self.bucket_name).remove([object_path])
        except Exception as exc:  # noqa: BLE001 - normalize SDK/network failures
            raise StorageUnavailableError("Cloud document deletion failed.") from exc

    def check_health(self) -> str:
        self.ensure_private_bucket(force_check=True)
        return "available"
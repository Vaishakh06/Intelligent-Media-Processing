import hashlib
import os
from typing import Optional, Tuple

from supabase import create_client, Client
from app.config import settings


class StorageClient:
    """Client for Supabase Storage operations with private bucket support."""

    def __init__(self):
        self.supabase: Client = create_client(
            settings.SUPABASE_URL, settings.SUPABASE_SERVICE_ROLE_KEY
        )
        self.bucket = settings.SUPABASE_STORAGE_BUCKET

    def upload(self, file_path: str, file_bytes: bytes, content_type: str) -> str:
        """Upload bytes to private Supabase Storage. Returns storage path."""
        try:
            self.supabase.storage.from_(self.bucket).upload(
                path=file_path,
                file=file_bytes,
                file_options={"content-type": content_type, "upsert": False},
            )
            return file_path
        except Exception as exc:
            raise StorageError(f"Failed to upload to storage: {exc}") from exc

    def download(self, file_path: str) -> bytes:
        """Download bytes from private Supabase Storage."""
        try:
            result = self.supabase.storage.from_(self.bucket).download(file_path)
            return result
        except Exception as exc:
            raise StorageError(f"Failed to download from storage: {exc}") from exc

    def get_signed_url(self, file_path: str, expires_in: int = 3600) -> str:
        """Generate a signed URL for private bucket access."""
        try:
            response = self.supabase.storage.from_(self.bucket).create_signed_url(
                file_path, expires_in
            )
            return response["signedURL"]
        except Exception as exc:
            raise StorageError(f"Failed to create signed URL: {exc}") from exc

    def delete(self, file_path: str) -> None:
        """Delete a file from storage."""
        try:
            self.supabase.storage.from_(self.bucket).remove([file_path])
        except Exception as exc:
            raise StorageError(f"Failed to delete from storage: {exc}") from exc


class StorageError(Exception):
    pass


def compute_sha256(file_bytes: bytes) -> str:
    return hashlib.sha256(file_bytes).hexdigest()


def generate_storage_path(original_filename: str, job_id) -> str:
    """Generate a unique storage path: uploads/{job_id}/{filename}."""
    return f"uploads/{job_id}/{original_filename}"

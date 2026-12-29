import io
import os
import sys
import uuid
from unittest.mock import MagicMock, patch
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.main import app
from app.api.dependencies import get_db_session, get_storage_client
from app.core.storage import StorageClient, StorageError
from app.db.models import ProcessingJob, DuplicateRelationship
from app.jobs.rq_queue import enqueue_job_safe


# ---- Fixtures ----

@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def mock_db_session():
    """Mock SQLAlchemy session."""
    session = MagicMock()
    session.query.return_value.filter.return_value.first.return_value = None
    return session


@pytest.fixture
def mock_storage_client():
    """Mock Supabase Storage client."""
    storage = MagicMock(spec=StorageClient)
    storage.upload.return_value = "uploads/test/test.jpg"
    storage.download.return_value = b"fake image bytes"
    storage.get_signed_url.return_value = "https://example.com/signed-url"
    return storage


@pytest.fixture
def override_deps(mock_db_session, mock_storage_client):
    """Override FastAPI dependencies with mocks."""
    app.dependency_overrides[get_db_session] = lambda: mock_db_session
    app.dependency_overrides[get_storage_client] = lambda: mock_storage_client
    yield
    app.dependency_overrides.clear()


@pytest.fixture
def mock_enqueue_job_safe():
    """Mock enqueue_job_safe in the routes module."""
    with patch("app.api.routes.enqueue_job_safe") as m:
        yield m


# ---- Helper to create a valid JPEG-like file ----

def _make_jpeg_bytes(size_kb: int = 10) -> bytes:
    """Create a minimal valid JPEG file (SOI + EOI markers + filler)."""
    # JPEG SOI marker
    data = b"\xff\xd8\xff\xe0"
    data += b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    # Add filler to reach desired size
    data += b"\x00" * (size_kb * 1024 - len(data))
    # JPEG EOI marker
    data += b"\xff\xd9"
    return data


def _make_png_bytes() -> bytes:
    """Create a minimal valid PNG file."""
    return (
        b"\x89PNG\r\n\x1a\n"
        b"\x00\x00\x00\rIHDR"
        b"\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00"
        b"\x90wS\xde"
        b"\x00\x00\x00\x0cIDAT"
        b"\x08\xd7c\xf8\x0f\x00\x00\x01\x01\x00\x18\xdd\x8d\xb4"
        b"\x00\x00\x00\x00IEND\xaeB\x60\x82"
    )


def _make_webp_bytes() -> bytes:
    """Create a minimal valid WebP file."""
    return b"RIFF\x24\x00\x00\x00WEBPVP8 \x20\x00\x00\x00\x00\x00\x00\x00\x00\x00"


# ---- Tests ----

class TestUploadValid:
    def test_valid_jpeg_upload(self, client, mock_db_session, mock_storage_client, override_deps, mock_enqueue_job_safe):
        file_bytes = _make_jpeg_bytes()
        mock_enqueue_job_safe.return_value = "rq-job-123"
        response = client.post(
            "/api/upload",
            files={"file": ("test.jpg", io.BytesIO(file_bytes), "image/jpeg")},
        )
        assert response.status_code == 202, response.text
        data = response.json()
        assert "processing_id" in data
        assert data["status"] == "pending"
        assert data["message"] is not None
        assert data["duplicate_of"] is None

        # Verify storage was called
        mock_storage_client.upload.assert_called_once()
        # Verify DB add and commit
        mock_db_session.add.assert_called()
        mock_db_session.commit.assert_called()
        mock_enqueue_job_safe.assert_called_once()

    def test_valid_png_upload(self, client, mock_db_session, mock_storage_client, override_deps, mock_enqueue_job_safe):
        file_bytes = _make_png_bytes()
        mock_enqueue_job_safe.return_value = "rq-job-123"
        response = client.post(
            "/api/upload",
            files={"file": ("test.png", io.BytesIO(file_bytes), "image/png")},
        )
        assert response.status_code == 202, response.text
        data = response.json()
        assert "processing_id" in data
        assert data["status"] == "pending"

    def test_valid_webp_upload(self, client, mock_db_session, mock_storage_client, override_deps, mock_enqueue_job_safe):
        file_bytes = _make_webp_bytes()
        mock_enqueue_job_safe.return_value = "rq-job-123"
        response = client.post(
            "/api/upload",
            files={"file": ("test.webp", io.BytesIO(file_bytes), "image/webp")},
        )
        assert response.status_code == 202, response.text
        data = response.json()
        assert "processing_id" in data
        assert data["status"] == "pending"

    def test_duplicate_upload_original_pending(self, client, mock_db_session, mock_storage_client, override_deps, mock_enqueue_job_safe):
        """Duplicate of a pending original: new job is queued as pending."""
        file_bytes = _make_jpeg_bytes()
        mock_enqueue_job_safe.return_value = "rq-job-123"

        existing_job = MagicMock(spec=ProcessingJob)
        existing_job.id = uuid.uuid4()
        existing_job.sha256 = "existing_hash"
        existing_job.status = "pending"

        mock_db_session.query.return_value.filter.return_value.first.return_value = existing_job

        with patch("app.api.routes.compute_sha256", return_value="existing_hash"):
            response = client.post(
                "/api/upload",
                files={"file": ("test.jpg", io.BytesIO(file_bytes), "image/jpeg")},
            )

        assert response.status_code == 202, response.text
        data = response.json()
        assert data["duplicate_of"] == str(existing_job.id)
        assert data["status"] == "pending"
        assert data["message"] == "Image uploaded successfully. Processing queued."

        added_objects = [call.args[0] for call in mock_db_session.add.call_args_list]
        assert any(isinstance(obj, DuplicateRelationship) for obj in added_objects)
        mock_enqueue_job_safe.assert_called_once()

    def test_duplicate_upload_original_completed(self, client, mock_db_session, mock_storage_client, override_deps, mock_enqueue_job_safe):
        """Duplicate of a completed original: new job is marked completed (results available from original)."""
        file_bytes = _make_jpeg_bytes()

        existing_job = MagicMock(spec=ProcessingJob)
        existing_job.id = uuid.uuid4()
        existing_job.sha256 = "existing_hash"
        existing_job.status = "completed"

        mock_db_session.query.return_value.filter.return_value.first.return_value = existing_job

        with patch("app.api.routes.compute_sha256", return_value="existing_hash"):
            response = client.post(
                "/api/upload",
                files={"file": ("test.jpg", io.BytesIO(file_bytes), "image/jpeg")},
            )

        assert response.status_code == 202, response.text
        data = response.json()
        assert data["duplicate_of"] == str(existing_job.id)
        assert data["status"] == "completed"

        added_objects = [call.args[0] for call in mock_db_session.add.call_args_list]
        assert any(isinstance(obj, DuplicateRelationship) for obj in added_objects)
        mock_enqueue_job_safe.assert_not_called()

    def test_duplicate_upload_original_failed(self, client, mock_db_session, mock_storage_client, override_deps, mock_enqueue_job_safe):
        """Duplicate of a failed original: new job is queued as pending for retry."""
        file_bytes = _make_jpeg_bytes()
        mock_enqueue_job_safe.return_value = "rq-job-123"

        existing_job = MagicMock(spec=ProcessingJob)
        existing_job.id = uuid.uuid4()
        existing_job.sha256 = "existing_hash"
        existing_job.status = "failed"

        mock_db_session.query.return_value.filter.return_value.first.return_value = existing_job

        with patch("app.api.routes.compute_sha256", return_value="existing_hash"):
            response = client.post(
                "/api/upload",
                files={"file": ("test.jpg", io.BytesIO(file_bytes), "image/jpeg")},
            )

        assert response.status_code == 202, response.text
        data = response.json()
        assert data["duplicate_of"] == str(existing_job.id)
        assert data["status"] == "pending"

        added_objects = [call.args[0] for call in mock_db_session.add.call_args_list]
        assert any(isinstance(obj, DuplicateRelationship) for obj in added_objects)
        mock_enqueue_job_safe.assert_called_once()


class TestUploadInvalid:
    def test_invalid_format_text_file(self, client, mock_db_session, mock_storage_client, override_deps):
        file_bytes = b"This is not an image, it is a text file."
        response = client.post(
            "/api/upload",
            files={"file": ("test.txt", io.BytesIO(file_bytes), "text/plain")},
        )
        assert response.status_code == 400, response.text
        assert "Unsupported file type" in response.json()["detail"]

    def test_empty_file(self, client, mock_db_session, mock_storage_client, override_deps):
        response = client.post(
            "/api/upload",
            files={"file": ("empty.jpg", io.BytesIO(b""), "image/jpeg")},
        )
        assert response.status_code == 400, response.text
        assert "empty" in response.json()["detail"].lower()

    def test_oversized_file(self, client, mock_db_session, mock_storage_client, override_deps):
        # Create a file larger than 10 MB
        large_file = b"\x00" * (11 * 1024 * 1024)
        response = client.post(
            "/api/upload",
            files={"file": ("large.jpg", io.BytesIO(large_file), "image/jpeg")},
        )
        assert response.status_code == 413, response.text
        assert "exceeds" in response.json()["detail"].lower()


class TestUploadStorageFailure:
    def test_storage_upload_failure(self, client, mock_db_session, override_deps):
        file_bytes = _make_jpeg_bytes()

        # Mock storage to raise on upload
        failing_storage = MagicMock(spec=StorageClient)
        failing_storage.upload.side_effect = StorageError("Storage unavailable")
        app.dependency_overrides[get_storage_client] = lambda: failing_storage
        app.dependency_overrides[get_db_session] = lambda: mock_db_session

        try:
            response = client.post(
                "/api/upload",
                files={"file": ("test.jpg", io.BytesIO(file_bytes), "image/jpeg")},
            )
            assert response.status_code == 502, response.text
            assert "store" in response.json()["detail"].lower()
        finally:
            app.dependency_overrides.clear()


class TestUploadDatabaseFailure:
    def test_database_failure_after_storage_success(self, client, mock_db_session, mock_storage_client, override_deps):
        file_bytes = _make_jpeg_bytes()

        # Mock DB to fail on commit
        mock_db_session.commit.side_effect = Exception("DB connection lost")

        response = client.post(
            "/api/upload",
            files={"file": ("test.jpg", io.BytesIO(file_bytes), "image/jpeg")},
        )
        assert response.status_code == 500, response.text
        # Verify storage delete was attempted for cleanup
        mock_storage_client.delete.assert_called_once()


class TestHealth:
    def test_health_endpoint(self, client):
        response = client.get("/api/health")
        assert response.status_code == 200
        assert response.json()["status"] == "ok"

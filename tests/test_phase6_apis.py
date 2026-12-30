import io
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
from app.core.storage import StorageClient
from app.db.models import ProcessingJob, AnalysisResult, DuplicateRelationship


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


def _make_jpeg_bytes() -> bytes:
    """Create a minimal valid JPEG file."""
    data = b"\xff\xd8\xff\xe0"
    data += b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    data += b"\x00" * (10 * 1024 - len(data))
    data += b"\xff\xd9"
    return data


# =====================================================================
# Status endpoint tests
# =====================================================================

class TestStatusEndpoint:
    def test_status_pending_job(self, client, mock_db_session, mock_storage_client, override_deps):
        """Test status endpoint for a pending job."""
        job_id = uuid.uuid4()
        mock_job = MagicMock(spec=ProcessingJob)
        mock_job.id = job_id
        mock_job.status = "pending"
        mock_job.created_at = datetime.now(timezone.utc)
        mock_job.started_at = None
        mock_job.completed_at = None
        mock_job.failed_at = None
        mock_job.retry_count = 0
        mock_job.max_retries = 3
        mock_job.error_message = None
        mock_job.next_retry_at = None

        mock_db_session.query.return_value.filter.return_value.first.return_value = mock_job

        response = client.get(f"/api/status/{job_id}")
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["processing_id"] == str(job_id)
        assert data["status"] == "pending"
        assert data["created_at"] is not None

    def test_status_processing_job(self, client, mock_db_session, mock_storage_client, override_deps):
        """Test status endpoint for a processing job."""
        job_id = uuid.uuid4()
        mock_job = MagicMock(spec=ProcessingJob)
        mock_job.id = job_id
        mock_job.status = "processing"
        mock_job.created_at = datetime.now(timezone.utc)
        mock_job.started_at = datetime.now(timezone.utc)
        mock_job.completed_at = None
        mock_job.failed_at = None
        mock_job.retry_count = 0
        mock_job.max_retries = 3
        mock_job.error_message = None
        mock_job.next_retry_at = None

        mock_db_session.query.return_value.filter.return_value.first.return_value = mock_job

        response = client.get(f"/api/status/{job_id}")
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["status"] == "processing"
        assert data["started_at"] is not None

    def test_status_completed_job(self, client, mock_db_session, mock_storage_client, override_deps):
        """Test status endpoint for a completed job."""
        job_id = uuid.uuid4()
        mock_job = MagicMock(spec=ProcessingJob)
        mock_job.id = job_id
        mock_job.status = "completed"
        mock_job.created_at = datetime.now(timezone.utc)
        mock_job.started_at = datetime.now(timezone.utc)
        mock_job.completed_at = datetime.now(timezone.utc)
        mock_job.failed_at = None
        mock_job.retry_count = 0
        mock_job.max_retries = 3
        mock_job.error_message = None
        mock_job.next_retry_at = None

        mock_db_session.query.return_value.filter.return_value.first.return_value = mock_job

        response = client.get(f"/api/status/{job_id}")
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["status"] == "completed"
        assert data["completed_at"] is not None

    def test_status_failed_job(self, client, mock_db_session, mock_storage_client, override_deps):
        """Test status endpoint for a failed job."""
        job_id = uuid.uuid4()
        mock_job = MagicMock(spec=ProcessingJob)
        mock_job.id = job_id
        mock_job.status = "failed"
        mock_job.created_at = datetime.now(timezone.utc)
        mock_job.started_at = datetime.now(timezone.utc)
        mock_job.completed_at = None
        mock_job.failed_at = datetime.now(timezone.utc)
        mock_job.retry_count = 3
        mock_job.max_retries = 3
        mock_job.error_message = "Processing failed after 3 retries"
        mock_job.next_retry_at = None

        mock_db_session.query.return_value.filter.return_value.first.return_value = mock_job

        response = client.get(f"/api/status/{job_id}")
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["status"] == "failed"
        assert data["error_message"] == "Processing failed after 3 retries"
        assert data["retry_count"] == 3

    def test_status_unknown_id(self, client, mock_db_session, mock_storage_client, override_deps):
        """Test status endpoint with unknown processing ID."""
        mock_db_session.query.return_value.filter.return_value.first.return_value = None

        response = client.get("/api/status/00000000-0000-0000-0000-000000000000")
        assert response.status_code == 404, response.text
        assert "not found" in response.json()["detail"].lower()

    def test_status_invalid_id_format(self, client, mock_db_session, mock_storage_client, override_deps):
        """Test status endpoint with invalid UUID format."""
        response = client.get("/api/status/not-a-uuid")
        assert response.status_code == 400, response.text
        assert "invalid" in response.json()["detail"].lower()


# =====================================================================
# Results endpoint tests
# =====================================================================

class TestResultsEndpoint:
    def test_results_completed_job(self, client, mock_db_session, mock_storage_client, override_deps):
        """Test results endpoint for a completed job with analysis results."""
        job_id = uuid.uuid4()

        mock_job = MagicMock(spec=ProcessingJob)
        mock_job.id = job_id
        mock_job.status = "completed"

        mock_db_session.query.return_value.filter.return_value.first.return_value = mock_job

        # Mock analysis results
        mock_ar1 = MagicMock(spec=AnalysisResult)
        mock_ar1.check_name = "blur"
        mock_ar1.check_result = {
            "outcome": "sharp",
            "score": 150.5,
            "is_blurry": False,
            "details": {"method": "Laplacian variance", "threshold": 100.0},
        }
        mock_ar1.confidence = 0.85

        mock_ar2 = MagicMock(spec=AnalysisResult)
        mock_ar2.check_name = "dimensions"
        mock_ar2.check_result = {
            "outcome": "valid",
            "score": None,
            "is_valid": True,
            "details": {"width": 400, "height": 300, "format": "JPEG"},
        }
        mock_ar2.confidence = 0.95

        mock_db_session.query.return_value.filter.return_value.all.return_value = [mock_ar1, mock_ar2]

        response = client.get(f"/api/results/{job_id}")
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["processing_id"] == str(job_id)
        assert data["status"] == "completed"
        assert "blur" in data["checks"]
        assert "dimensions" in data["checks"]
        assert data["checks"]["blur"]["outcome"] == "sharp"
        assert data["checks"]["blur"]["confidence"] == 0.85
        assert data["checks"]["dimensions"]["outcome"] == "valid"
        assert data["summary"]["total_checks"] == 2
        assert data["summary"]["completed_checks"] == 2

    def test_results_pending_job(self, client, mock_db_session, mock_storage_client, override_deps):
        """Test results endpoint for a pending job (no results yet)."""
        job_id = uuid.uuid4()

        mock_job = MagicMock(spec=ProcessingJob)
        mock_job.id = job_id
        mock_job.status = "pending"

        mock_db_session.query.return_value.filter.return_value.first.return_value = mock_job

        response = client.get(f"/api/results/{job_id}")
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["status"] == "pending"
        assert data["checks"] == {}
        assert "not yet available" in data["summary"]["message"]

    def test_results_processing_job(self, client, mock_db_session, mock_storage_client, override_deps):
        """Test results endpoint for a processing job."""
        job_id = uuid.uuid4()

        mock_job = MagicMock(spec=ProcessingJob)
        mock_job.id = job_id
        mock_job.status = "processing"

        mock_db_session.query.return_value.filter.return_value.first.return_value = mock_job

        response = client.get(f"/api/results/{job_id}")
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["status"] == "processing"
        assert data["checks"] == {}

    def test_results_failed_job(self, client, mock_db_session, mock_storage_client, override_deps):
        """Test results endpoint for a failed job."""
        job_id = uuid.uuid4()

        mock_job = MagicMock(spec=ProcessingJob)
        mock_job.id = job_id
        mock_job.status = "failed"
        mock_job.error_message = "Storage download failed"

        mock_db_session.query.return_value.filter.return_value.first.return_value = mock_job

        response = client.get(f"/api/results/{job_id}")
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["status"] == "failed"
        assert data["checks"] == {}
        assert "not yet available" in data["summary"]["message"]

    def test_results_unknown_id(self, client, mock_db_session, mock_storage_client, override_deps):
        """Test results endpoint with unknown processing ID."""
        mock_db_session.query.return_value.filter.return_value.first.return_value = None

        response = client.get("/api/results/00000000-0000-0000-0000-000000000000")
        assert response.status_code == 404, response.text

    def test_results_invalid_id_format(self, client, mock_db_session, mock_storage_client, override_deps):
        """Test results endpoint with invalid UUID format."""
        response = client.get("/api/results/not-a-uuid")
        assert response.status_code == 400, response.text

    def test_results_no_analysis_records(self, client, mock_db_session, mock_storage_client, override_deps):
        """Test results endpoint for completed job with no analysis records."""
        job_id = uuid.uuid4()

        mock_job = MagicMock(spec=ProcessingJob)
        mock_job.id = job_id
        mock_job.status = "completed"

        mock_db_session.query.return_value.filter.return_value.first.return_value = mock_job
        mock_db_session.query.return_value.filter.return_value.all.return_value = []

        response = client.get(f"/api/results/{job_id}")
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["status"] == "completed"
        assert data["checks"] == {}
        assert data["summary"]["total_checks"] == 0


class TestDuplicateResults:
    """Test that duplicate jobs return the original job's analysis results."""

    def test_results_duplicate_job_returns_original_results(
        self, client, mock_db_session, mock_storage_client, override_deps
    ):
        """Test results endpoint returns original job's checks for a duplicate job."""
        duplicate_job_id = uuid.uuid4()
        original_job_id = uuid.uuid4()

        # Mock the duplicate job (requested)
        mock_job = MagicMock(spec=ProcessingJob)
        mock_job.id = duplicate_job_id
        mock_job.status = "completed"

        # Mock the duplicate relationship pointing to the original job
        mock_dup_rel = MagicMock(spec=DuplicateRelationship)
        mock_dup_rel.duplicate_job_id = original_job_id

        # Mock analysis results from the original job
        mock_ar1 = MagicMock(spec=AnalysisResult)
        mock_ar1.check_name = "blur"
        mock_ar1.check_result = {
            "outcome": "sharp",
            "score": 150.5,
            "is_blurry": False,
            "details": {"method": "Laplacian variance", "threshold": 100.0},
        }
        mock_ar1.confidence = 0.85

        mock_ar2 = MagicMock(spec=AnalysisResult)
        mock_ar2.check_name = "dimensions"
        mock_ar2.check_result = {
            "outcome": "valid",
            "score": None,
            "is_valid": True,
            "details": {"width": 400, "height": 300, "format": "JPEG"},
        }
        mock_ar2.confidence = 0.95

        # Chain 1: query(ProcessingJob).filter(...).first() → mock_job (completed duplicate)
        mock_db_session.query.return_value.filter.return_value.first.return_value = mock_job

        # Chain 2: query(DuplicateRelationship).filter(...).filter(...).first() → mock_dup_rel
        mock_db_session.query.return_value.filter.return_value.filter.return_value.first.return_value = mock_dup_rel

        # Chain 3: query(AnalysisResult).filter(...).all() → original job's results
        mock_db_session.query.return_value.filter.return_value.all.return_value = [
            mock_ar1,
            mock_ar2,
        ]

        response = client.get(f"/api/results/{duplicate_job_id}")
        assert response.status_code == 200, response.text
        data = response.json()
        # processing_id stays as the requested duplicate ID
        assert data["processing_id"] == str(duplicate_job_id)
        assert data["status"] == "completed"
        assert "blur" in data["checks"]
        assert "dimensions" in data["checks"]
        assert data["checks"]["blur"]["outcome"] == "sharp"
        assert data["checks"]["blur"]["confidence"] == 0.85
        assert data["checks"]["dimensions"]["outcome"] == "valid"
        assert data["summary"]["total_checks"] == 2
        assert data["summary"]["completed_checks"] == 2
        assert data["summary"]["failed_checks"] == 0

    def test_duplicate_exact_result_is_corrected_without_changing_original(
        self, client, mock_db_session, mock_storage_client, override_deps
    ):
        """Duplicate responses should report exact_duplicate while retaining all checks."""
        duplicate_job_id = uuid.uuid4()
        original_job_id = uuid.uuid4()

        mock_job = MagicMock(spec=ProcessingJob)
        mock_job.id = duplicate_job_id
        mock_job.status = "completed"

        mock_dup_rel = MagicMock(spec=DuplicateRelationship)
        mock_dup_rel.duplicate_job_id = original_job_id

        check_names = [
            "blur",
            "brightness",
            "dimensions",
            "ocr",
            "plate_validation",
            "duplicate_exact",
            "duplicate_similar",
        ]
        original_results = []
        for check_name in check_names:
            mock_result = MagicMock(spec=AnalysisResult)
            mock_result.check_name = check_name
            mock_result.check_result = {
                "outcome": "unique" if check_name == "duplicate_exact" else "ok",
                "details": {
                    "original": True,
                    "hash": "original-hash",
                },
            }
            mock_result.confidence = 1.0
            original_results.append(mock_result)

        mock_db_session.query.return_value.filter.return_value.first.return_value = mock_job
        mock_db_session.query.return_value.filter.return_value.filter.return_value.first.return_value = mock_dup_rel
        mock_db_session.query.return_value.filter.return_value.all.return_value = original_results

        response = client.get(f"/api/results/{duplicate_job_id}")

        assert response.status_code == 200, response.text
        data = response.json()
        assert set(data["checks"]) == set(check_names)
        assert data["checks"]["duplicate_exact"]["outcome"] == "exact_duplicate"
        assert data["checks"]["duplicate_exact"]["details"]["is_duplicate"] is True
        assert data["checks"]["duplicate_exact"]["details"]["duplicate_of"] == str(original_job_id)
        assert data["checks"]["duplicate_exact"]["details"]["original"] is True
        assert data["checks"]["duplicate_exact"]["details"]["hash"] == "original-hash"
        assert data["processing_id"] == str(duplicate_job_id)


# =====================================================================
# Upload endpoint still works (backward compatibility)
# =====================================================================

class TestUploadBackwardCompatibility:
    def test_upload_still_works(self, client, mock_db_session, mock_storage_client, override_deps):
        """Test that upload endpoint still works after adding status/results endpoints."""
        file_bytes = b"\xff\xd8\xff\xe0" + b"\x00" * 100 + b"\xff\xd9"
        mock_db_session.query.return_value.filter.return_value.first.return_value = None

        with patch("app.api.routes.enqueue_job_safe", return_value="rq-job-123"):
            response = client.post(
                "/api/upload",
                files={"file": ("test.jpg", io.BytesIO(file_bytes), "image/jpeg")},
            )
        assert response.status_code == 202, response.text
        data = response.json()
        assert "processing_id" in data
        assert data["status"] == "pending"
        assert data["message"] == "Image uploaded successfully. Processing queued."

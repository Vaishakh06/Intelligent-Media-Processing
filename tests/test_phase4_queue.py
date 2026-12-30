import io
import os
import sys
import threading
import uuid
from unittest.mock import MagicMock, patch
from datetime import datetime, timezone, timedelta

import psycopg2
import pytest
from fastapi.testclient import TestClient
from PIL import Image as PILImage

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.main import app
from app.api.dependencies import get_db_session, get_storage_client
from app.core.storage import StorageClient, StorageError
from app.db.models import ProcessingJob, AnalysisResult, DuplicateRelationship
from app.jobs.rq_queue import (
    enqueue_job,
    enqueue_job_safe,
    recover_pending_jobs,
    recover_stuck_jobs,
    recover_jobs_ready_for_retry,
)
from app.jobs.tasks import process_image
from app.config import settings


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


# ---- Helpers ----

def _make_jpeg_bytes(size_kb: int = 10) -> bytes:
    """Create a minimal valid JPEG file (SOI + EOI markers + filler)."""
    data = b"\xff\xd8\xff\xe0"
    data += b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    data += b"\x00" * (size_kb * 1024 - len(data))
    data += b"\xff\xd9"
    return data


# ---- Queue tests ----

class TestQueueEnqueue:
    def test_enqueue_job_success(self):
        """Test successful enqueue to Redis queue."""
        with patch("app.jobs.rq_queue.get_queue") as mock_get_queue:
            mock_queue = MagicMock()
            mock_rq_job = MagicMock()
            mock_rq_job.id = "rq-job-123"
            mock_queue.enqueue.return_value = mock_rq_job
            mock_get_queue.return_value = mock_queue

            result = enqueue_job(uuid.uuid4())
            assert result == "rq-job-123"
            mock_queue.enqueue.assert_called_once()

    def test_enqueue_job_failure(self):
        """Test enqueue failure returns None (Redis down)."""
        with patch("app.jobs.rq_queue.get_queue") as mock_get_queue:
            mock_queue = MagicMock()
            mock_queue.enqueue.side_effect = Exception("Redis connection failed")
            mock_get_queue.return_value = mock_queue

            result = enqueue_job(uuid.uuid4())
            assert result is None


class TestRecoverPendingJobs:
    def test_recover_pending_jobs_reenqueues(self):
        """Test that pending jobs are re-enqueued."""
        job1 = MagicMock(spec=ProcessingJob)
        job1.id = uuid.uuid4()
        job1.status = "pending"
        job1.rq_job_id = None

        job2 = MagicMock(spec=ProcessingJob)
        job2.id = uuid.uuid4()
        job2.status = "pending"
        job2.rq_job_id = None

        mock_session = MagicMock()
        mock_query = mock_session.query.return_value
        mock_query.filter.return_value = mock_query
        mock_query.all.return_value = [job1, job2]
        mock_query.first.return_value = None

        mock_engine = MagicMock()

        with patch("app.jobs.rq_queue.get_engine", return_value=mock_engine), \
             patch("app.jobs.rq_queue.SessionLocal", return_value=mock_session), \
             patch("app.jobs.rq_queue.enqueue_job", return_value="rq-job-id") as mock_enqueue:
            result = recover_pending_jobs()
            assert len(result) == 2
            assert mock_enqueue.call_count == 2

    def test_recover_pending_jobs_enqueue_failure(self):
        """Test recovery when re-enqueue also fails."""
        job1 = MagicMock(spec=ProcessingJob)
        job1.id = uuid.uuid4()
        job1.status = "pending"
        job1.rq_job_id = None

        mock_session = MagicMock()
        mock_query = mock_session.query.return_value
        mock_query.filter.return_value = mock_query
        mock_query.all.return_value = [job1]
        mock_query.first.return_value = None

        mock_engine = MagicMock()

        with patch("app.jobs.rq_queue.get_engine", return_value=mock_engine), \
             patch("app.jobs.rq_queue.SessionLocal", return_value=mock_session), \
             patch("app.jobs.rq_queue.enqueue_job", return_value=None):
            result = recover_pending_jobs()
            assert len(result) == 0


class TestRecoverStuckJobs:
    def test_recover_stuck_jobs(self):
        """Test that stuck processing jobs with old heartbeat are recovered."""
        old_time = datetime.now(timezone.utc) - timedelta(minutes=20)

        stuck_job = MagicMock(spec=ProcessingJob)
        stuck_job.id = uuid.uuid4()
        stuck_job.status = "processing"
        stuck_job.last_heartbeat_at = old_time

        mock_session = MagicMock()
        mock_query = mock_session.query.return_value
        # Chain: query().filter().filter().all() -- only stuck job passes filter
        mock_filter1 = MagicMock()
        mock_filter2 = MagicMock()
        mock_filter2.all.return_value = [stuck_job]
        mock_filter1.filter.return_value = mock_filter2
        mock_query.filter.return_value = mock_filter1

        mock_engine = MagicMock()

        with patch("app.jobs.rq_queue.get_engine", return_value=mock_engine), \
             patch("app.jobs.rq_queue.SessionLocal", return_value=mock_session):
            result = recover_stuck_jobs(timeout_minutes=10)
            assert len(result) == 1
            assert result[0] == str(stuck_job.id)
            assert stuck_job.status == "pending"
            mock_session.commit.assert_called()

    def test_recover_stuck_jobs_no_heartbeat(self):
        """Test recovery of processing jobs with no heartbeat at all."""
        stuck_job = MagicMock(spec=ProcessingJob)
        stuck_job.id = uuid.uuid4()
        stuck_job.status = "processing"
        stuck_job.last_heartbeat_at = None

        mock_session = MagicMock()
        mock_query = mock_session.query.return_value
        # Chain: query().filter().filter().all()
        mock_filter1 = MagicMock()
        mock_filter2 = MagicMock()
        mock_filter2.all.return_value = [stuck_job]
        mock_filter1.filter.return_value = mock_filter2
        mock_query.filter.return_value = mock_filter1

        mock_engine = MagicMock()

        with patch("app.jobs.rq_queue.get_engine", return_value=mock_engine), \
             patch("app.jobs.rq_queue.SessionLocal", return_value=mock_session):
            result = recover_stuck_jobs(timeout_minutes=10)
            assert len(result) == 1


# ---- Task tests ----

class TestProcessImageTask:
    def test_process_image_success(self):
        """Test successful image processing task."""
        processing_id = str(uuid.uuid4())

        mock_db_job = MagicMock(spec=ProcessingJob)
        mock_db_job.id = uuid.UUID(processing_id)
        mock_db_job.status = "pending"
        mock_db_job.sha256 = "test_hash"
        mock_db_job.storage_path = "uploads/test/test.jpg"

        mock_session = MagicMock()
        mock_session.query.return_value.filter.return_value.first.return_value = mock_db_job

        mock_storage = MagicMock()
        img_buf = io.BytesIO()
        PILImage.new("RGB", (10, 10), color=(128, 128, 128)).save(img_buf, format="JPEG")
        mock_storage.download.return_value = img_buf.getvalue()

        with patch("app.jobs.tasks._get_db_session", return_value=mock_session), \
             patch("app.jobs.tasks.StorageClient", return_value=mock_storage), \
             patch("app.jobs.tasks.run_all_checks", return_value={}), \
             patch("app.jobs.tasks.imagehash"), \
             patch("app.jobs.tasks._get_existing_exact_hashes", return_value=[]), \
             patch("app.jobs.tasks._get_existing_similar_hashes", return_value=[]):
            process_image(processing_id)

        assert mock_db_job.status == "completed"
        assert mock_db_job.completed_at is not None
        mock_session.commit.assert_called()
        assert mock_session.close.called

    def test_process_image_stores_one_actual_duplicate_similar_result(self):
        """The perceptual hash should be merged into the real analysis result."""
        processing_id = str(uuid.uuid4())

        mock_db_job = MagicMock(spec=ProcessingJob)
        mock_db_job.id = uuid.UUID(processing_id)
        mock_db_job.status = "pending"
        mock_db_job.sha256 = "test_hash"
        mock_db_job.storage_path = "uploads/test/test.jpg"

        mock_session = MagicMock()
        mock_session.query.return_value.filter.return_value.first.return_value = mock_db_job

        mock_storage = MagicMock()
        img_buf = io.BytesIO()
        PILImage.new("RGB", (10, 10), color=(128, 128, 128)).save(img_buf, format="JPEG")
        mock_storage.download.return_value = img_buf.getvalue()

        analysis_results = {
            "blur": {"check_name": "blur", "confidence": 0.9},
            "brightness": {"check_name": "brightness", "confidence": 0.9},
            "dimensions": {"check_name": "dimensions", "confidence": 0.9},
            "ocr": {"check_name": "ocr", "confidence": 0.9},
            "plate_validation": {"check_name": "plate_validation", "confidence": 0.9},
            "duplicate_exact": {"check_name": "duplicate_exact", "confidence": 1.0},
            "duplicate_similar": {
                "check_name": "duplicate_similar",
                "outcome": "visually_unique",
                "confidence": 0.8,
                "details": {"min_hamming_distance": 20},
            },
        }

        with patch("app.jobs.tasks._get_db_session", return_value=mock_session), \
             patch("app.jobs.tasks.StorageClient", return_value=mock_storage), \
             patch("app.jobs.tasks.run_all_checks", return_value=analysis_results), \
             patch("app.jobs.tasks.imagehash.average_hash", return_value="phash-value"), \
             patch("app.jobs.tasks._get_existing_exact_hashes", return_value=[]), \
             patch("app.jobs.tasks._get_existing_similar_hashes", return_value=[]):
            process_image(processing_id)

        saved_results = [
            call.args[0]
            for call in mock_session.add.call_args_list
            if isinstance(call.args[0], AnalysisResult)
        ]
        duplicate_results = [
            result for result in saved_results
            if result.check_name == "duplicate_similar"
        ]

        assert len(saved_results) == 7
        assert len(duplicate_results) == 1
        assert duplicate_results[0].check_result["outcome"] == "visually_unique"
        assert duplicate_results[0].check_result["details"]["min_hamming_distance"] == 20
        assert duplicate_results[0].check_result["details"]["phash"] == "phash-value"

    def test_process_image_job_not_found(self):
        """Test processing task when job not found in DB."""
        processing_id = str(uuid.uuid4())

        mock_session = MagicMock()
        mock_session.query.return_value.filter.return_value.first.return_value = None

        with patch("app.jobs.tasks._get_db_session", return_value=mock_session):
            process_image(processing_id)

    def test_process_image_failure_with_retries(self):
        """Test processing task failure with retry remaining."""
        processing_id = str(uuid.uuid4())

        mock_db_job = MagicMock(spec=ProcessingJob)
        mock_db_job.id = uuid.UUID(processing_id)
        mock_db_job.status = "pending"
        mock_db_job.retry_count = 0

        mock_session = MagicMock()
        mock_session.query.return_value.filter.return_value.first.return_value = mock_db_job

        mock_storage = MagicMock()
        img_buf = io.BytesIO()
        PILImage.new("RGB", (10, 10), color=(128, 128, 128)).save(img_buf, format="JPEG")
        mock_storage.download.return_value = img_buf.getvalue()

        with patch("app.jobs.tasks._get_db_session", return_value=mock_session), \
             patch("app.jobs.tasks.StorageClient", return_value=mock_storage), \
             patch("app.jobs.tasks.run_all_checks", side_effect=Exception("Simulated processing error")), \
             patch("app.jobs.tasks.imagehash"), \
             patch("app.jobs.tasks._get_existing_exact_hashes", return_value=[]), \
             patch("app.jobs.tasks._get_existing_similar_hashes", return_value=[]):
            with pytest.raises(Exception, match="Simulated processing error"):
                process_image(processing_id)

        assert mock_db_job.status == "pending"
        assert mock_db_job.retry_count == 1
        assert mock_db_job.next_retry_at is not None
        assert mock_session.close.called

    def test_process_image_storage_failure_uses_retry_status_and_reraises(self):
        """Transient storage failures should use the existing retry mechanism."""
        processing_id = str(uuid.uuid4())

        mock_db_job = MagicMock(spec=ProcessingJob)
        mock_db_job.id = uuid.UUID(processing_id)
        mock_db_job.status = "processing"
        mock_db_job.retry_count = 0
        mock_db_job.storage_path = "uploads/test/test.jpg"

        mock_session = MagicMock()
        mock_session.query.return_value.filter.return_value.first.return_value = mock_db_job

        mock_storage = MagicMock()
        storage_error = StorageError("temporary storage outage")
        mock_storage.download.side_effect = storage_error

        with patch("app.jobs.tasks._get_db_session", return_value=mock_session), \
             patch("app.jobs.tasks.StorageClient", return_value=mock_storage):
            with pytest.raises(StorageError) as raised:
                process_image(processing_id)

        assert raised.value is storage_error
        assert mock_db_job.status == "pending"
        assert mock_db_job.retry_count == 1
        assert mock_db_job.next_retry_at is not None
        mock_session.close.assert_called()

    def test_process_image_storage_failure_exhausted_retries(self):
        """Storage failures should be terminal after retry_count exceeds MAX_RETRIES."""
        processing_id = str(uuid.uuid4())

        mock_db_job = MagicMock(spec=ProcessingJob)
        mock_db_job.id = uuid.UUID(processing_id)
        mock_db_job.status = "processing"
        mock_db_job.retry_count = settings.MAX_RETRIES
        mock_db_job.storage_path = "uploads/test/test.jpg"

        mock_session = MagicMock()
        mock_session.query.return_value.filter.return_value.first.return_value = mock_db_job

        mock_storage = MagicMock()
        mock_storage.download.side_effect = StorageError("storage unavailable")

        with patch("app.jobs.tasks._get_db_session", return_value=mock_session), \
             patch("app.jobs.tasks.StorageClient", return_value=mock_storage):
            with pytest.raises(StorageError):
                process_image(processing_id)

        assert mock_db_job.status == "failed"
        assert mock_db_job.retry_count == settings.MAX_RETRIES + 1
        assert mock_db_job.failed_at is not None
        assert mock_db_job.next_retry_at is None

    def test_process_image_failure_retries_exhausted(self):
        """Test processing task failure with retries exhausted."""
        processing_id = str(uuid.uuid4())

        mock_db_job = MagicMock()
        mock_db_job.id = uuid.UUID(processing_id)
        mock_db_job.status = "processing"
        mock_db_job.max_retries = 3
        mock_db_job.storage_path = "uploads/test/test.jpg"
        mock_db_job.sha256 = "test_hash"
        mock_db_job.retry_count = 4

        mock_session = MagicMock()
        mock_session.query.return_value.filter.return_value.first.return_value = mock_db_job

        mock_storage = MagicMock()
        img_buf = io.BytesIO()
        PILImage.new("RGB", (10, 10), color=(128, 128, 128)).save(img_buf, format="JPEG")
        mock_storage.download.return_value = img_buf.getvalue()

        with patch("app.jobs.tasks._get_db_session", return_value=mock_session), \
             patch("app.jobs.tasks.StorageClient", return_value=mock_storage), \
             patch("app.jobs.tasks.run_all_checks", side_effect=Exception("Final failure")), \
             patch("app.jobs.tasks.imagehash"), \
             patch("app.jobs.tasks._get_existing_exact_hashes", return_value=[]), \
             patch("app.jobs.tasks._get_existing_similar_hashes", return_value=[]):
            with pytest.raises(Exception, match="Final failure"):
                process_image(processing_id)

        assert mock_db_job.status == "failed"
        assert mock_db_job.failed_at is not None
        assert mock_db_job.next_retry_at is None
        assert mock_db_job.retry_count == 5


class TestTransactionRecovery:
    """Test SQLAlchemy transaction recovery when commits fail."""

    def test_safe_commit_rolls_back_on_failure(self):
        """_safe_commit should call session.rollback() when session.commit() fails."""
        from app.jobs.tasks import _safe_commit

        session = MagicMock()
        session.commit.side_effect = Exception("Commit failed")

        with pytest.raises(Exception, match="Commit failed"):
            _safe_commit(session)

        session.rollback.assert_called_once()

    def test_completed_commit_failure_rolls_back_and_persists_retry_status(self):
        """A failed completed commit should be rolled back before retry status is saved."""
        processing_id = str(uuid.uuid4())

        mock_db_job = MagicMock(spec=ProcessingJob)
        mock_db_job.id = uuid.UUID(processing_id)
        mock_db_job.status = "pending"
        mock_db_job.retry_count = 0
        mock_db_job.storage_path = "uploads/test/test.jpg"
        mock_db_job.sha256 = "test_hash"

        mock_session = MagicMock()
        mock_session.query.return_value.filter.return_value.first.return_value = mock_db_job

        events = []
        persisted_status = {}
        commit_count = 0

        def commit():
            nonlocal commit_count
            commit_count += 1
            events.append("commit")
            if commit_count == 4:
                raise Exception("TypeError: Object of type bool_ is not JSON serializable")
            if commit_count == 5:
                persisted_status.update(
                    status=mock_db_job.status,
                    retry_count=mock_db_job.retry_count,
                    error_message=mock_db_job.error_message,
                )

        def rollback():
            events.append("rollback")

        mock_session.commit.side_effect = commit
        mock_session.rollback.side_effect = rollback

        mock_storage = MagicMock()
        img_buf = io.BytesIO()
        PILImage.new("RGB", (10, 10), color=(128, 128, 128)).save(img_buf, format="JPEG")
        mock_storage.download.return_value = img_buf.getvalue()

        with patch("app.jobs.tasks._get_db_session", return_value=mock_session), \
             patch("app.jobs.tasks.StorageClient", return_value=mock_storage), \
             patch("app.jobs.tasks.run_all_checks", return_value={}), \
             patch("app.jobs.tasks.imagehash"), \
             patch("app.jobs.tasks._get_existing_exact_hashes", return_value=[]), \
             patch("app.jobs.tasks._get_existing_similar_hashes", return_value=[]):
            with pytest.raises(Exception, match="bool_ is not JSON serializable"):
                process_image(processing_id)

        assert events.count("rollback") == 2
        assert events.index("rollback") < events.index("commit", events.index("rollback"))
        assert persisted_status["status"] == "pending"
        assert persisted_status["retry_count"] == 1
        assert persisted_status["error_message"] == (
            "TypeError: Object of type bool_ is not JSON serializable"
        )

    def test_process_image_commit_failure_in_handler(self):
        """When commit fails in the exception handler, rollback is called and exception propagates."""
        processing_id = str(uuid.uuid4())

        mock_db_job = MagicMock(spec=ProcessingJob)
        mock_db_job.id = uuid.UUID(processing_id)
        mock_db_job.status = "pending"
        mock_db_job.retry_count = 0
        mock_db_job.storage_path = "uploads/test/test.jpg"
        mock_db_job.sha256 = "test_hash"

        mock_session = MagicMock()
        mock_session.query.return_value.filter.return_value.first.return_value = mock_db_job

        # Make session.commit() raise (simulating JSONB serialization failure)
        mock_session.commit.side_effect = Exception("Commit failed")

        mock_storage = MagicMock()
        img_buf = io.BytesIO()
        PILImage.new("RGB", (10, 10), color=(128, 128, 128)).save(img_buf, format="JPEG")
        mock_storage.download.return_value = img_buf.getvalue()

        with patch("app.jobs.tasks._get_db_session", return_value=mock_session), \
             patch("app.jobs.tasks.StorageClient", return_value=mock_storage), \
             patch("app.jobs.tasks.run_all_checks", side_effect=Exception("Processing error")), \
             patch("app.jobs.tasks.imagehash"), \
             patch("app.jobs.tasks._get_existing_exact_hashes", return_value=[]), \
             patch("app.jobs.tasks._get_existing_similar_hashes", return_value=[]):
            with pytest.raises(Exception, match="Commit failed"):
                process_image(processing_id)

        # rollback should have been called (from _safe_commit in the exception handler)
        mock_session.rollback.assert_called()

    def test_store_phash_ssl_error_propagates_with_rollback(self):
        """When _store_phash() raises SSL EOF during its SELECT query,
        the exception handler rolls back and re-raises the original error.
        """
        processing_id = str(uuid.uuid4())

        mock_db_job = MagicMock(spec=ProcessingJob)
        mock_db_job.id = uuid.UUID(processing_id)
        mock_db_job.status = "processing"
        mock_db_job.retry_count = 0
        mock_db_job.storage_path = "uploads/test/test.jpg"
        mock_db_job.sha256 = "test_hash"

        mock_session = MagicMock()
        mock_session.query.return_value.filter.return_value.first.return_value = mock_db_job

        mock_storage = MagicMock()
        img_buf = io.BytesIO()
        PILImage.new("RGB", (10, 10), color=(128, 128, 128)).save(img_buf, format="JPEG")
        mock_storage.download.return_value = img_buf.getvalue()

    def test_store_phash_ssl_error_propagates_with_rollback(self):
        """When _store_phash() raises SSL EOF during its SELECT query,
        the exception handler tries to update job status, the session query
        also fails (PendingRollbackError), rollback is called, and the
        original SSL error propagates.
        """
        processing_id = str(uuid.uuid4())

        mock_db_job = MagicMock(spec=ProcessingJob)
        mock_db_job.id = uuid.UUID(processing_id)
        mock_db_job.status = "processing"
        mock_db_job.retry_count = 0
        mock_db_job.storage_path = "uploads/test/test.jpg"
        mock_db_job.sha256 = "test_hash"

        mock_session = MagicMock()

        # First query() call (fetching the job at line 158) succeeds;
        # subsequent calls (exception handler at line 240) raise SSL EOF
        call_count = [0]

        def query_side_effect(*args, **kwargs):
            call_count[0] += 1
            if call_count[0] == 1:
                mock_query = MagicMock()
                mock_query.filter.return_value.first.return_value = mock_db_job
                return mock_query
            else:
                raise psycopg2.OperationalError("SSL SYSCALL error: EOF detected")

        mock_session.query.side_effect = query_side_effect

        mock_storage = MagicMock()
        img_buf = io.BytesIO()
        PILImage.new("RGB", (10, 10), color=(128, 128, 128)).save(img_buf, format="JPEG")
        mock_storage.download.return_value = img_buf.getvalue()

        # _store_phash() raises SSL EOF during its SELECT query
        mock_store_phash = MagicMock(side_effect=psycopg2.OperationalError(
            "SSL SYSCALL error: EOF detected"
        ))

        with patch("app.jobs.tasks._get_db_session", return_value=mock_session), \
             patch("app.jobs.tasks.StorageClient", return_value=mock_storage), \
             patch("app.jobs.tasks.run_all_checks", return_value={}), \
             patch("app.jobs.tasks.imagehash"), \
             patch("app.jobs.tasks._get_existing_exact_hashes", return_value=[]), \
             patch("app.jobs.tasks._get_existing_similar_hashes", return_value=[]):
            with pytest.raises(Exception, match="SSL SYSCALL error: EOF detected"):
                process_image(processing_id)

        # rollback should have been called (from inner except in exception handler)
        mock_session.rollback.assert_called()

    def test_store_phash_ssl_failure_uses_fresh_session_and_preserves_original_error(self):
        """A broken phash session is rolled back and closed before status recovery."""
        processing_id = str(uuid.uuid4())
        events = []

        def make_job():
            job = MagicMock(spec=ProcessingJob)
            job.id = uuid.UUID(processing_id)
            job.status = "processing"
            job.retry_count = 0
            job.storage_path = "uploads/test/test.jpg"
            job.sha256 = "test_hash"
            return job

        initial_job = make_job()
        analysis_job = make_job()
        store_job = make_job()
        recovery_job = make_job()

        initial_session = MagicMock()
        initial_session.query.return_value.filter.return_value.first.return_value = initial_job
        initial_session.close.side_effect = lambda: events.append("initial_close")

        analysis_session = MagicMock()
        analysis_session.query.return_value.filter.return_value.first.return_value = analysis_job
        analysis_session.close.side_effect = lambda: events.append("analysis_close")

        original_error = psycopg2.OperationalError(
            "SSL SYSCALL error: EOF detected"
        )

        store_session = MagicMock()
        store_session.query.side_effect = original_error
        store_session.rollback.side_effect = lambda: events.append("store_rollback")
        store_session.close.side_effect = lambda: events.append("store_close")

        recovery_session = MagicMock()
        recovery_query = MagicMock()
        recovery_query.filter.return_value.first.return_value = recovery_job
        recovery_session.query.side_effect = lambda *args, **kwargs: (
            events.append("recovery_query") or recovery_query
        )
        recovery_session.close.side_effect = lambda: events.append("recovery_close")

        mock_storage = MagicMock()
        img_buf = io.BytesIO()
        PILImage.new("RGB", (10, 10), color=(128, 128, 128)).save(img_buf, format="JPEG")
        mock_storage.download.return_value = img_buf.getvalue()

        sessions = iter([
            initial_session,
            analysis_session,
            store_session,
            recovery_session,
        ])

        with patch("app.jobs.tasks._get_db_session", side_effect=lambda: next(sessions)), \
             patch("app.jobs.tasks.StorageClient", return_value=mock_storage), \
             patch("app.jobs.tasks.run_all_checks", return_value={}), \
             patch("app.jobs.tasks.imagehash"), \
             patch("app.jobs.tasks._get_existing_exact_hashes", return_value=[]), \
             patch("app.jobs.tasks._get_existing_similar_hashes", return_value=[]):
            with pytest.raises(psycopg2.OperationalError, match="SSL SYSCALL error"):
                process_image(processing_id)

        assert events.index("store_rollback") < events.index("recovery_query")
        assert "store_close" in events
        assert "recovery_close" in events
        assert recovery_job.status == "pending"
        assert recovery_job.retry_count == 1
        assert recovery_session.commit.called

    def test_database_unavailable_during_error_handling_preserves_original_error(self):
        """Failure to create a recovery session must not mask the processing error."""
        processing_id = str(uuid.uuid4())

        mock_db_job = MagicMock(spec=ProcessingJob)
        mock_db_job.id = uuid.UUID(processing_id)
        mock_db_job.status = "processing"
        mock_db_job.retry_count = 0
        mock_db_job.storage_path = "uploads/test/test.jpg"
        mock_db_job.sha256 = "test_hash"

        initial_session = MagicMock()
        initial_session.query.return_value.filter.return_value.first.return_value = mock_db_job

        analysis_session = MagicMock()
        analysis_session.query.return_value.filter.return_value.first.return_value = mock_db_job

        original_error = psycopg2.OperationalError(
            "SSL SYSCALL error: EOF detected"
        )

        store_session = MagicMock()
        store_session.query.side_effect = original_error

        recovery_error = psycopg2.OperationalError("database unavailable")
        sessions = iter([
            initial_session,
            analysis_session,
            store_session,
        ])

        def get_session():
            try:
                return next(sessions)
            except StopIteration:
                raise recovery_error

        mock_storage = MagicMock()
        img_buf = io.BytesIO()
        PILImage.new("RGB", (10, 10), color=(128, 128, 128)).save(img_buf, format="JPEG")
        mock_storage.download.return_value = img_buf.getvalue()

        with patch("app.jobs.tasks._get_db_session", side_effect=get_session), \
             patch("app.jobs.tasks.StorageClient", return_value=mock_storage), \
             patch("app.jobs.tasks.run_all_checks", return_value={}), \
             patch("app.jobs.tasks.imagehash"), \
             patch("app.jobs.tasks._get_existing_exact_hashes", return_value=[]), \
             patch("app.jobs.tasks._get_existing_similar_hashes", return_value=[]):
            with pytest.raises(psycopg2.OperationalError) as raised:
                process_image(processing_id)

        assert raised.value is original_error
        initial_session.close.assert_called_once()
        analysis_session.close.assert_called_once()
        store_session.rollback.assert_called_once()
        store_session.close.assert_called_once()

class TestUploadEnqueueIntegration:
    def test_upload_enqueues_job(self, client, mock_db_session, mock_storage_client, override_deps):
        """Test that upload enqueues a job to RQ."""
        file_bytes = _make_jpeg_bytes()
        mock_db_session.query.return_value.filter.return_value.first.return_value = None

        with patch("app.api.routes.enqueue_job_safe", return_value="rq-job-456") as mock_enqueue:
            response = client.post(
                "/api/upload",
                files={"file": ("test.jpg", io.BytesIO(file_bytes), "image/jpeg")},
            )

        assert response.status_code == 202, response.text
        mock_enqueue.assert_called_once()

    def test_upload_enqueue_failure_job_stays_pending(self, client, mock_db_session, mock_storage_client, override_deps):
        """Test that when enqueue fails, job stays pending."""
        file_bytes = _make_jpeg_bytes()
        mock_db_session.query.return_value.filter.return_value.first.return_value = None

        with patch("app.api.routes.enqueue_job_safe", return_value=None) as mock_enqueue:
            response = client.post(
                "/api/upload",
                files={"file": ("test.jpg", io.BytesIO(file_bytes), "image/jpeg")},
            )

        assert response.status_code == 202, response.text
        data = response.json()
        assert data["status"] == "pending"

    def test_upload_duplicate_completed_no_enqueue(self, client, mock_db_session, mock_storage_client, override_deps):
        """Test that duplicate of completed job is not enqueued."""
        file_bytes = _make_jpeg_bytes()

        existing_job = MagicMock(spec=ProcessingJob)
        existing_job.id = uuid.uuid4()
        existing_job.sha256 = "existing_hash"
        existing_job.status = "completed"

        mock_db_session.query.return_value.filter.return_value.first.return_value = existing_job

        with patch("app.api.routes.compute_sha256", return_value="existing_hash"), \
             patch("app.api.routes.enqueue_job_safe") as mock_enqueue:
            response = client.post(
                "/api/upload",
                files={"file": ("test.jpg", io.BytesIO(file_bytes), "image/jpeg")},
            )

        assert response.status_code == 202, response.text
        data = response.json()
        assert data["status"] == "completed"
        mock_enqueue.assert_not_called()


# ---- Reliability tests ----

class TestNoDuplicateEnqueue:
    """Test that pending-job recovery does not enqueue the same job twice."""

    def test_recover_pending_skips_jobs_with_rq_job_id(self):
        """Jobs that already have an rq_job_id should not be re-enqueued."""
        job_with_rq = MagicMock(spec=ProcessingJob)
        job_with_rq.id = uuid.uuid4()
        job_with_rq.status = "pending"
        job_with_rq.rq_job_id = "existing-rq-job-id"  # Already enqueued

        job_without_rq = MagicMock(spec=ProcessingJob)
        job_without_rq.id = uuid.uuid4()
        job_without_rq.status = "pending"
        job_without_rq.rq_job_id = None  # Not yet enqueued

        mock_session = MagicMock()
        mock_query = mock_session.query.return_value
        # Each .filter() returns the same mock, .all() returns filtered results
        # (SQL filter rq_job_id.is_(None) excludes job_with_rq)
        mock_query.filter.return_value = mock_query
        mock_query.all.return_value = [job_without_rq]
        mock_query.first.return_value = None

        mock_engine = MagicMock()

        with patch("app.jobs.rq_queue.get_engine", return_value=mock_engine), \
             patch("app.jobs.rq_queue.SessionLocal", return_value=mock_session), \
             patch("app.jobs.rq_queue.enqueue_job", return_value="new-rq-job") as mock_enqueue:
            result = recover_pending_jobs()

            # Only the job without rq_job_id should be re-enqueued
            assert len(result) == 1
            assert result[0] == str(job_without_rq.id)
            mock_enqueue.assert_called_once_with(job_without_rq.id)

    def test_enqueue_job_safe_skips_already_enqueued(self):
        """enqueue_job_safe should not enqueue if rq_job_id already set."""
        processing_id = uuid.uuid4()
        existing_rq_id = "existing-rq-123"

        mock_session = MagicMock()
        # _job_already_enqueued queries the job and finds rq_job_id set
        mock_job = MagicMock(spec=ProcessingJob)
        mock_job.rq_job_id = existing_rq_id
        mock_session.query.return_value.filter.return_value.first.return_value = mock_job

        mock_engine = MagicMock()

        with patch("app.jobs.rq_queue.SessionLocal", return_value=mock_session), \
             patch("app.jobs.rq_queue.get_engine", return_value=mock_engine):
            result = enqueue_job_safe(processing_id)
            assert result == existing_rq_id  # Returns existing ID, doesn't re-enqueue

    def test_periodic_recovery_no_double_enqueue(self):
        """Periodic recovery should not double-enqueue jobs with rq_job_id."""
        # This tests that recover_pending_jobs filters out jobs with rq_job_id
        job = MagicMock(spec=ProcessingJob)
        job.id = uuid.uuid4()
        job.status = "pending"
        job.rq_job_id = "already-has-rq-id"

        mock_session = MagicMock()
        mock_query = mock_session.query.return_value
        mock_filter = MagicMock()
        mock_filter.all.return_value = [job]
        mock_query.filter.return_value = mock_filter

        mock_engine = MagicMock()

        with patch("app.jobs.rq_queue.get_engine", return_value=mock_engine), \
             patch("app.jobs.rq_queue.SessionLocal", return_value=mock_session), \
             patch("app.jobs.rq_queue.enqueue_job") as mock_enqueue:
            result = recover_pending_jobs()
            assert len(result) == 0
            mock_enqueue.assert_not_called()


class TestRetryConsistency:
    """Test retry_count and next_retry_at consistency.

    Note: RQ 1.x Job API uses retries_left, not retry_count.
    Retry count is tracked in the database (see TestRetryHandling).
    """

    def test_retry_intervals_configuration(self):
        """Verify retry intervals are configured for exponential backoff."""
        from app.jobs.rq_queue import get_retry_intervals
        intervals = get_retry_intervals()
        assert intervals == [60, 120, 240]
        assert len(intervals) == settings.MAX_RETRIES

    def test_calculate_next_retry_exponential(self):
        """Verify next_retry_at uses exponential backoff."""
        from app.jobs.tasks import _calculate_next_retry

        before = datetime.now(timezone.utc)

        # retry_count 0 -> ~60s
        t0 = _calculate_next_retry(0)
        diff0 = int((t0 - before).total_seconds())
        assert 58 <= diff0 <= 62, f"Expected ~60s, got {diff0}s"

        # retry_count 1 -> ~120s
        t1 = _calculate_next_retry(1)
        diff1 = int((t1 - before).total_seconds())
        assert 118 <= diff1 <= 122, f"Expected ~120s, got {diff1}s"

        # retry_count 2 -> ~240s
        t2 = _calculate_next_retry(2)
        diff2 = int((t2 - before).total_seconds())
        assert 238 <= diff2 <= 242, f"Expected ~240s, got {diff2}s"


class TestRetryRecovery:
    """Test recovery of jobs due for retry."""

    def test_recover_jobs_ready_for_retry(self):
        """Jobs with next_retry_at in the past should be re-enqueued."""
        past_time = datetime.now(timezone.utc) - timedelta(seconds=30)
        future_time = datetime.now(timezone.utc) + timedelta(seconds=300)

        due_job = MagicMock(spec=ProcessingJob)
        due_job.id = uuid.uuid4()
        due_job.status = "pending"
        due_job.retry_count = 0
        due_job.max_retries = 3
        due_job.next_retry_at = past_time
        due_job.rq_job_id = None

        not_due_job = MagicMock(spec=ProcessingJob)
        not_due_job.id = uuid.uuid4()
        not_due_job.status = "pending"
        not_due_job.retry_count = 0
        not_due_job.max_retries = 3
        not_due_job.next_retry_at = future_time
        not_due_job.rq_job_id = None

        exhausted_job = MagicMock(spec=ProcessingJob)
        exhausted_job.id = uuid.uuid4()
        exhausted_job.status = "pending"
        exhausted_job.retry_count = 3
        exhausted_job.max_retries = 3
        exhausted_job.next_retry_at = past_time
        exhausted_job.rq_job_id = None

        mock_session = MagicMock()
        mock_query = mock_session.query.return_value
        # SQL filters: status=pending, next_retry_at IS NOT NULL, next_retry_at <= now,
        # retry_count < max_retries -> only due_job passes
        mock_query.filter.return_value = mock_query
        mock_query.all.return_value = [due_job]
        mock_query.first.return_value = None

        mock_engine = MagicMock()

        with patch("app.jobs.rq_queue.get_engine", return_value=mock_engine), \
             patch("app.jobs.rq_queue.SessionLocal", return_value=mock_session), \
             patch("app.jobs.rq_queue.enqueue_job", return_value="rq-job-new") as mock_enqueue:
            result = recover_jobs_ready_for_retry()

            # Only the due job should be re-enqueued
            assert len(result) == 1
            assert result[0] == str(due_job.id)
            mock_enqueue.assert_called_once_with(due_job.id)

    def test_recover_jobs_ready_for_retry_skips_enqueued(self):
        """Jobs that already have rq_job_id should be skipped in retry recovery."""
        due_job = MagicMock(spec=ProcessingJob)
        due_job.id = uuid.uuid4()
        due_job.status = "pending"
        due_job.retry_count = 0
        due_job.max_retries = 3
        due_job.next_retry_at = datetime.now(timezone.utc) - timedelta(seconds=30)
        due_job.rq_job_id = "existing-rq-id"  # Already enqueued

        mock_session = MagicMock()
        mock_query = mock_session.query.return_value
        # SQL filter excludes this job (rq_job_id is not NULL)
        mock_query.filter.return_value = mock_query
        mock_query.all.return_value = []
        mock_query.first.return_value = None

        mock_engine = MagicMock()

        with patch("app.jobs.rq_queue.get_engine", return_value=mock_engine), \
             patch("app.jobs.rq_queue.SessionLocal", return_value=mock_session), \
             patch("app.jobs.rq_queue.enqueue_job") as mock_enqueue:
            result = recover_jobs_ready_for_retry()
            assert len(result) == 0
            mock_enqueue.assert_not_called()


# ---- Periodic recovery tests ----

class TestPeriodicRecovery:
    """Test that periodic recovery runs stuck-job recovery in addition to pending recovery."""

    def test_periodic_recovery_runs_stuck_job_recovery(self):
        """Periodic recovery should call both recover_pending_jobs and recover_stuck_jobs."""
        from app.jobs.rq_queue import start_periodic_recovery

        stop_event = threading.Event()

        # Make stop_event.wait return True after first iteration to break the loop
        def wait_and_stop(timeout=None):
            stop_event.set()
            return True

        with patch("app.jobs.rq_queue.recover_pending_jobs", return_value=[]) as mock_pending, \
             patch("app.jobs.rq_queue.recover_stuck_jobs", return_value=["job-1"]) as mock_stuck, \
             patch.object(stop_event, "wait", side_effect=wait_and_stop):
            start_periodic_recovery(stop_event)
            # Both should have been called once before loop exits
            mock_pending.assert_called_once()
            mock_stuck.assert_called_once()


# ---- Retry handling regression tests ----
# These tests verify that process_image handles failures without
# rq_job.retry_count (which doesn't exist in RQ 1.x Job API).
# Instead, retry_count is tracked in the database.

class TestRetryHandling:
    """Test retry handling without rq_job.retry_count."""

    def test_process_image_failure_no_rq_job(self):
        """Task should handle failure when get_current_job() returns None."""
        processing_id = str(uuid.uuid4())

        mock_db_job = MagicMock(spec=ProcessingJob)
        mock_db_job.id = uuid.UUID(processing_id)
        mock_db_job.status = "pending"
        mock_db_job.retry_count = 0
        mock_db_job.storage_path = "uploads/test/test.jpg"
        mock_db_job.sha256 = "test_hash"

        mock_session = MagicMock()
        mock_session.query.return_value.filter.return_value.first.return_value = mock_db_job

        mock_storage = MagicMock()
        img_buf = io.BytesIO()
        PILImage.new("RGB", (10, 10), color=(128, 128, 128)).save(img_buf, format="JPEG")
        mock_storage.download.return_value = img_buf.getvalue()

        with patch("app.jobs.tasks._get_db_session", return_value=mock_session), \
             patch("app.jobs.tasks.StorageClient", return_value=mock_storage), \
             patch("app.jobs.tasks.run_all_checks", side_effect=Exception("Simulated error")), \
             patch("app.jobs.tasks.imagehash"), \
             patch("app.jobs.tasks._get_existing_exact_hashes", return_value=[]), \
             patch("app.jobs.tasks._get_existing_similar_hashes", return_value=[]):
            with pytest.raises(Exception, match="Simulated error"):
                process_image(processing_id)

        # retry_count should be incremented in the database
        assert mock_db_job.retry_count == 1
        assert mock_db_job.status == "pending"
        assert mock_db_job.next_retry_at is not None

    def test_process_image_failure_retries_exhausted(self):
        """When retry_count >= max_retries, job should be marked failed."""
        processing_id = str(uuid.uuid4())

        mock_db_job = MagicMock(spec=ProcessingJob)
        mock_db_job.id = uuid.UUID(processing_id)
        mock_db_job.status = "processing"
        mock_db_job.retry_count = 3  # Already at 3, next failure makes it 4
        mock_db_job.max_retries = 3

        mock_session = MagicMock()
        mock_session.query.return_value.filter.return_value.first.return_value = mock_db_job

        mock_storage = MagicMock()
        img_buf = io.BytesIO()
        PILImage.new("RGB", (10, 10), color=(128, 128, 128)).save(img_buf, format="JPEG")
        mock_storage.download.return_value = img_buf.getvalue()

        with patch("app.jobs.tasks._get_db_session", return_value=mock_session), \
             patch("app.jobs.tasks.StorageClient", return_value=mock_storage), \
             patch("app.jobs.tasks.run_all_checks", side_effect=Exception("Final failure")), \
             patch("app.jobs.tasks.imagehash"), \
             patch("app.jobs.tasks._get_existing_exact_hashes", return_value=[]), \
             patch("app.jobs.tasks._get_existing_similar_hashes", return_value=[]):
            with pytest.raises(Exception, match="Final failure"):
                process_image(processing_id)

        assert mock_db_job.status == "failed"
        assert mock_db_job.failed_at is not None
        assert mock_db_job.next_retry_at is None
        assert mock_db_job.retry_count == 4

    def test_process_image_retry_increments_count(self):
        """Each failure should increment retry_count in the database."""
        processing_id = str(uuid.uuid4())

        mock_db_job = MagicMock(spec=ProcessingJob)
        mock_db_job.id = uuid.UUID(processing_id)
        mock_db_job.status = "pending"
        mock_db_job.retry_count = 0
        mock_db_job.max_retries = 3
        mock_db_job.storage_path = "uploads/test/test.jpg"
        mock_db_job.sha256 = "test_hash"

        mock_session = MagicMock()
        mock_session.query.return_value.filter.return_value.first.return_value = mock_db_job

        mock_storage = MagicMock()
        img_buf = io.BytesIO()
        PILImage.new("RGB", (10, 10), color=(128, 128, 128)).save(img_buf, format="JPEG")
        mock_storage.download.return_value = img_buf.getvalue()

        with patch("app.jobs.tasks._get_db_session", return_value=mock_session), \
             patch("app.jobs.tasks.StorageClient", return_value=mock_storage), \
             patch("app.jobs.tasks.run_all_checks", side_effect=Exception("Error 1")), \
             patch("app.jobs.tasks.imagehash"), \
             patch("app.jobs.tasks._get_existing_exact_hashes", return_value=[]), \
             patch("app.jobs.tasks._get_existing_similar_hashes", return_value=[]):
            with pytest.raises(Exception, match="Error 1"):
                process_image(processing_id)

        assert mock_db_job.retry_count == 1
        assert mock_db_job.status == "pending"
        assert mock_db_job.next_retry_at is not None

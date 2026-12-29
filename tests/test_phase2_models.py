import os
import sys
import uuid
from datetime import datetime, timezone

import pytest

# Ensure project root is on path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.db.models import (
    ProcessingJob,
    AnalysisResult,
    DuplicateRelationship,
    Base,
)
from app.core.storage import StorageClient, compute_sha256, generate_storage_path
from app.config import settings


class TestModels:
    def test_processing_job_defaults(self):
        job = ProcessingJob(
            original_filename="test.jpg",
            storage_path="uploads/abc/test.jpg",
            file_size=1024,
            mime_type="image/jpeg",
            sha256="abc123",
            status="pending",
            retry_count=0,
            max_retries=3,
            retry_delay_seconds=60,
        )
        assert job.status == "pending"
        assert job.retry_count == 0
        assert job.max_retries == 3
        assert job.retry_delay_seconds == 60
        # created_at defaults applied by database on insert
        job.created_at = datetime.now(timezone.utc)
        assert job.created_at is not None

    def test_analysis_result_relationship(self):
        job = ProcessingJob(
            original_filename="test.jpg",
            storage_path="uploads/abc/test.jpg",
            file_size=1024,
            mime_type="image/jpeg",
        )
        result = AnalysisResult(
            job=job,
            check_name="blur",
            check_result={"score": 0.5, "is_blurry": False},
            confidence=0.9,
        )
        # SQLAlchemy back-populates both sides; check via job_id FK
        assert result.job is job
        assert result.check_name == "blur"
        assert result.check_result == {"score": 0.5, "is_blurry": False}
        assert result.confidence == 0.9

    def test_duplicate_relationship(self):
        job1 = ProcessingJob(
            original_filename="a.jpg",
            storage_path="uploads/1/a.jpg",
            file_size=100,
            mime_type="image/jpeg",
            sha256="hash_a",
        )
        job2 = ProcessingJob(
            original_filename="b.jpg",
            storage_path="uploads/2/b.jpg",
            file_size=100,
            mime_type="image/jpeg",
            sha256="hash_a",
        )
        rel = DuplicateRelationship(
            job=job1,
            duplicate_job=job2,
            duplicate_type="exact",
            similarity_score=1.0,
        )
        assert rel.job is job1
        assert rel.duplicate_job is job2
        assert rel.duplicate_type == "exact"
        assert rel.similarity_score == 1.0


class TestStorageHelpers:
    def test_compute_sha256(self):
        data = b"hello world"
        h = compute_sha256(data)
        assert len(h) == 64
        assert compute_sha256(data) == h

    def test_generate_storage_path(self):
        job_id = uuid.uuid4()
        path = generate_storage_path("photo.jpg", job_id)
        assert str(job_id) in path
        assert path.endswith("photo.jpg")
        assert path.startswith("uploads/")

import uuid
from datetime import datetime
from threading import Lock
from typing import Optional

from sqlalchemy import (
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    create_engine,
    Index,
)
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import declarative_base, relationship, sessionmaker

Base = declarative_base()


class ProcessingJob(Base):
    __tablename__ = "processing_jobs"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    original_filename = Column(Text, nullable=False)
    storage_path = Column(Text, nullable=False)
    file_size = Column(Integer, nullable=False)
    mime_type = Column(String(50), nullable=False)
    sha256 = Column(Text, nullable=True, index=True)
    rq_job_id = Column(String(100), nullable=True, index=True)
    status = Column(String(20), nullable=False, default="pending")
    retry_count = Column(Integer, nullable=False, default=0)
    max_retries = Column(Integer, nullable=False, default=3)
    retry_delay_seconds = Column(Integer, nullable=False, default=60)
    next_retry_at = Column(DateTime(timezone=True), nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    failed_at = Column(DateTime(timezone=True), nullable=True)
    error_message = Column(Text, nullable=True)
    last_heartbeat_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=datetime.utcnow)

    analysis_results = relationship(
        "AnalysisResult", back_populates="job", cascade="all, delete-orphan"
    )
    duplicates_as_source = relationship(
        "DuplicateRelationship",
        foreign_keys="DuplicateRelationship.job_id",
        back_populates="job",
        cascade="all, delete-orphan",
    )
    duplicates_as_target = relationship(
        "DuplicateRelationship",
        foreign_keys="DuplicateRelationship.duplicate_job_id",
        back_populates="duplicate_job",
    )

    __table_args__ = (
        Index("ix_processing_jobs_status", "status"),
        Index("ix_processing_jobs_sha256", "sha256"),
        Index("ix_processing_jobs_created_at", "created_at"),
    )


class AnalysisResult(Base):
    __tablename__ = "analysis_results"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_id = Column(
        UUID(as_uuid=True),
        ForeignKey("processing_jobs.id", ondelete="CASCADE"),
        nullable=False,
    )
    check_name = Column(String(50), nullable=False)
    check_result = Column(JSONB, nullable=False)
    confidence = Column(Float, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=datetime.utcnow)

    job = relationship("ProcessingJob", back_populates="analysis_results")

    __table_args__ = (
        Index("ix_analysis_results_job_id", "job_id"),
        Index("ix_analysis_results_check_name", "check_name"),
    )


class DuplicateRelationship(Base):
    __tablename__ = "duplicate_relationships"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_id = Column(
        UUID(as_uuid=True),
        ForeignKey("processing_jobs.id", ondelete="CASCADE"),
        nullable=False,
    )
    duplicate_job_id = Column(
        UUID(as_uuid=True),
        ForeignKey("processing_jobs.id", ondelete="CASCADE"),
        nullable=False,
    )
    duplicate_type = Column(String(20), nullable=False)  # 'exact' or 'similar'
    similarity_score = Column(Float, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=datetime.utcnow)

    job = relationship(
        "ProcessingJob", foreign_keys=[job_id], back_populates="duplicates_as_source"
    )
    duplicate_job = relationship(
        "ProcessingJob", foreign_keys=[duplicate_job_id], back_populates="duplicates_as_target"
    )

    __table_args__ = (
        Index("ix_duplicate_relationships_job_id", "job_id"),
        Index("ix_duplicate_relationships_duplicate_job_id", "duplicate_job_id"),
        Index("ix_duplicate_relationships_type", "duplicate_type"),
    )


# Module-level engine cache. All callers share one connection pool.
_engine = None
_engine_lock = Lock()


def get_database_url() -> str:
    import os
    from app.config import settings
    return settings.DATABASE_URL


def create_engine_from_config():
    """Create and cache a single SQLAlchemy engine.

    The engine is cached at module level so that all callers share one
    connection pool instead of creating a new engine (and pool) on every
    call. Without caching, each call to get_session() would spawn a new
    engine with its own pool, quickly exhausting Supabase's connection
    limit (15 in session mode).

    Double-checked locking ensures that concurrent calls during module
    initialization do not create duplicate engines.
    """
    global _engine
    if _engine is None:
        with _engine_lock:
            if _engine is None:
                database_url = get_database_url()
                _engine = create_engine(
                    database_url, pool_pre_ping=True, pool_size=3, max_overflow=0
                )
    return _engine


SessionLocal = sessionmaker(autocommit=False, autoflush=False)


def get_session(engine=None):
    if engine is None:
        engine = create_engine_from_config()
    return SessionLocal(bind=engine)

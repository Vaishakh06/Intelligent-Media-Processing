import logging
import traceback
import time
import io
from datetime import datetime, timezone, timedelta
from uuid import UUID

import numpy as np

from app.config import settings
from app.db.database import get_engine, SessionLocal
from app.db.models import ProcessingJob, AnalysisResult
from app.core.storage import StorageClient
from app.jobs.rq_queue import get_retry_intervals
from app.analysis.checks import run_all_checks
import imagehash

logger = logging.getLogger(__name__)


def _get_db_session():
    return SessionLocal(bind=get_engine())


def _close_session(session):
    """Close a session without allowing cleanup failures to mask worker errors."""
    if session is None:
        return
    try:
        session.close()
    except Exception:
        logger.exception("Failed to close database session")


def _safe_commit(session):
    """Commit the session, rolling back on failure so the session stays usable."""
    try:
        session.commit()
    except Exception:
        session.rollback()
        raise


def _update_heartbeat(session, job: ProcessingJob):
    """Update the worker heartbeat timestamp for a job."""
    job.last_heartbeat_at = datetime.now(timezone.utc)
    session.add(job)
    try:
        session.commit()
    except Exception:
        session.rollback()


def _to_native(obj):
    """Recursively convert NumPy types to native Python types for JSON serialization."""
    if isinstance(obj, np.bool_):
        return bool(obj)
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, np.floating):
        return float(obj)
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    if isinstance(obj, dict):
        return {k: _to_native(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_to_native(v) for v in obj]
    if isinstance(obj, tuple):
        return tuple(_to_native(v) for v in obj)
    return obj


def _calculate_next_retry(retry_count: int) -> datetime:
    """Calculate the next retry timestamp using exponential backoff intervals."""
    intervals = get_retry_intervals()
    if retry_count < len(intervals):
        delay = intervals[retry_count]
    else:
        delay = intervals[-1] * (2 ** (retry_count - len(intervals) + 1))
    return datetime.now(timezone.utc) + timedelta(seconds=delay)


def _get_existing_exact_hashes(session, exclude_job_id: UUID) -> list[str]:
    """Get SHA-256 hashes from all other processing jobs for exact duplicate check."""
    rows = (
        session.query(ProcessingJob.sha256)
        .filter(ProcessingJob.id != exclude_job_id)
        .filter(ProcessingJob.sha256.isnot(None))
        .all()
    )
    return [r[0] for r in rows if r[0]]


def _get_existing_similar_hashes(session, exclude_job_id: UUID) -> list[imagehash.ImageHash]:
    """
    Get perceptual hashes from previous analysis results for similar duplicate check.

    Perceptual hashes are stored in analysis_results.check_result under
    check_name='duplicate_similar', details.phash.
    """
    from sqlalchemy import cast, String

    rows = (
        session.query(AnalysisResult.check_result)
        .filter(AnalysisResult.job_id != exclude_job_id)
        .filter(AnalysisResult.check_name == "duplicate_similar")
        .all()
    )
    hashes = []
    for row in rows:
        result = row[0] or {}
        details = result.get("details", {}) if isinstance(result, dict) else {}
        phash_str = details.get("phash")
        if phash_str:
            try:
                hashes.append(imagehash.hex_to_hash(phash_str))
            except Exception:
                pass
    return hashes


def process_image(processing_id: str):
    """
    RQ job function to process an uploaded image.

    Status transitions:
      pending -> processing -> completed
      pending -> processing -> failed (on error, with retries)

    Downloads image from storage, runs all analysis checks,
    saves results to database, updates job status.
    """
    job_id = UUID(processing_id)
    session = None

    try:
        session = _get_db_session()

        # Fetch the job from the database
        db_job = session.query(ProcessingJob).filter(ProcessingJob.id == job_id).first()
        if db_job is None:
            logger.error("Job %s not found in database", processing_id)
            return

        # Transition to processing
        db_job.status = "processing"
        db_job.started_at = datetime.now(timezone.utc)
        db_job.last_heartbeat_at = datetime.now(timezone.utc)
        db_job.error_message = None
        session.add(db_job)
        _safe_commit(session)

        logger.info("Job %s: status -> processing", processing_id)
        storage_path = db_job.storage_path
        sha256_hash = db_job.sha256
        _close_session(session)
        session = None

        # Download image from storage
        storage = StorageClient()
        image_bytes = storage.download(storage_path)

        # Open image with Pillow
        from PIL import Image
        image = Image.open(io.BytesIO(image_bytes))
        if image.mode != "RGB":
            image = image.convert("RGB")

        session = _get_db_session()
        db_job = session.query(ProcessingJob).filter(ProcessingJob.id == job_id).first()
        if db_job is None:
            logger.error("Job %s not found in database", processing_id)
            return
        _update_heartbeat(session, db_job)

        # Get existing hashes for duplicate detection
        existing_exact_hashes = _get_existing_exact_hashes(session, job_id)
        existing_similar_hashes = _get_existing_similar_hashes(session, job_id)
        _close_session(session)
        session = None

        # Run all analysis checks
        analysis_results = run_all_checks(
            image=image,
            image_bytes=image_bytes,
            sha256_hash=sha256_hash,
            existing_exact_hashes=existing_exact_hashes,
            existing_similar_hashes=existing_similar_hashes,
        )

        # Store perceptual hash for future similar-duplicate comparisons
        sim_result = analysis_results.get("duplicate_similar")
        if sim_result is not None:
            sim_details = sim_result.setdefault("details", {})
            sim_details["phash"] = str(imagehash.average_hash(image))

        session = _get_db_session()
        db_job = session.query(ProcessingJob).filter(ProcessingJob.id == job_id).first()
        if db_job is None:
            logger.error("Job %s not found in database", processing_id)
            return

        # Save all analysis results to database
        for check_name, result in analysis_results.items():
            ar = AnalysisResult(
                job_id=job_id,
                check_name=check_name,
                check_result=_to_native(result),
                confidence=_to_native(result.get("confidence")),
            )
            session.add(ar)

        # Update heartbeat after analysis
        _update_heartbeat(session, db_job)

        # Transition to completed
        db_job.status = "completed"
        db_job.completed_at = datetime.now(timezone.utc)
        db_job.last_heartbeat_at = datetime.now(timezone.utc)
        session.add(db_job)
        _safe_commit(session)

        logger.info("Job %s: status -> completed", processing_id)

    except Exception as exc:
        if session is not None:
            try:
                session.rollback()
            except Exception:
                logger.exception("Failed to roll back database session")
            _close_session(session)
            session = None

        # Use a fresh session after a failed database operation. The failed
        # session may have an invalid transaction or broken SSL connection.
        recovery_session = None
        try:
            recovery_session = _get_db_session()
            db_job = (
                recovery_session.query(ProcessingJob)
                .filter(ProcessingJob.id == job_id)
                .first()
            )
            if db_job:
                db_job.retry_count = int(db_job.retry_count or 0) + 1
                retry_count = db_job.retry_count
                db_job.error_message = str(exc)
                db_job.last_heartbeat_at = datetime.now(timezone.utc)

                logger.error(
                    "Job %s: processing failed (attempt %d): %s",
                    processing_id,
                    retry_count,
                    exc,
                )
                logger.debug("Traceback: %s", traceback.format_exc())

                if retry_count > settings.MAX_RETRIES:
                    db_job.status = "failed"
                    db_job.failed_at = datetime.now(timezone.utc)
                    db_job.next_retry_at = None
                    logger.error(
                        "Job %s: status -> failed (retries exhausted)",
                        processing_id,
                    )
                else:
                    db_job.status = "pending"
                    db_job.next_retry_at = _calculate_next_retry(retry_count)
                    logger.info(
                        "Job %s: status -> pending (retry %d of %d, next in %ds)",
                        processing_id,
                        retry_count,
                        settings.MAX_RETRIES,
                        int((db_job.next_retry_at - datetime.now(timezone.utc)).total_seconds()),
                    )

                recovery_session.add(db_job)
                _safe_commit(recovery_session)
            else:
                logger.error(
                    "Job %s: processing failed: %s",
                    processing_id,
                    exc,
                )
                logger.debug("Traceback: %s", traceback.format_exc())
        except Exception as db_exc:
            logger.error(
                "Job %s: failed to update job status after error: %s",
                processing_id,
                db_exc,
            )
            if recovery_session is not None:
                try:
                    recovery_session.rollback()
                except Exception:
                    logger.exception("Failed to roll back recovery database session")
        finally:
            _close_session(recovery_session)

        # Re-raise so RQ can handle retries via its Retry mechanism
        raise
    finally:
        _close_session(session)

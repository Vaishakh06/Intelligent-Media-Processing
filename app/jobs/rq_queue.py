import logging
import threading
import time
from datetime import datetime, timezone, timedelta
from typing import Optional

from redis import Redis
from rq import Queue
from rq.job import Job as RQJob
from rq.exceptions import NoSuchJobError

from app.config import settings
from app.db.database import get_engine, SessionLocal
from app.db.models import ProcessingJob

logger = logging.getLogger(__name__)

QUEUE_NAME = "image_processing"

# Retry intervals for exponential backoff (seconds): 60s, 120s, 240s
RETRY_INTERVALS = [60, 120, 240]

# Periodic recovery interval (seconds)
PERIODIC_RECOVERY_INTERVAL = 60


def get_redis_connection() -> Redis:
    return Redis.from_url(settings.REDIS_URL)


def get_queue() -> Queue:
    return Queue(QUEUE_NAME, connection=get_redis_connection())


def enqueue_job(processing_id, job_timeout: int = 300) -> Optional[str]:
    """
    Enqueue a processing job to the RQ queue with delayed retry support.

    Uses RQ's Retry mechanism with exponential backoff intervals.
    Returns the RQ job ID on success, None on failure.
    """
    from rq.job import Retry

    queue = get_queue()
    try:
        rq_job = queue.enqueue(
            "app.jobs.tasks.process_image",
            str(processing_id),
            job_timeout=job_timeout,
            retry=Retry(max=settings.MAX_RETRIES, interval=RETRY_INTERVALS),
        )
        logger.info("Enqueued job %s as RQ job %s", processing_id, rq_job.id)
        return rq_job.id
    except Exception as exc:
        logger.error("Failed to enqueue job %s to Redis: %s", processing_id, exc)
        return None


def _store_rq_job_id(session, processing_id, rq_job_id: str):
    """Store the RQ job ID in the database for a processing job."""
    job = (
        session.query(ProcessingJob)
        .filter(ProcessingJob.id == processing_id)
        .first()
    )
    if job:
        job.rq_job_id = rq_job_id
        session.add(job)
        session.commit()


def _job_already_enqueued(session, processing_id) -> bool:
    """Check if a job already has an RQ job ID (i.e., already enqueued)."""
    job = (
        session.query(ProcessingJob)
        .filter(ProcessingJob.id == processing_id)
        .first()
    )
    return job is not None and job.rq_job_id is not None


def enqueue_job_safe(processing_id) -> Optional[str]:
    """
    Safely enqueue a job, preventing duplicate enqueues.

    Checks if the job already has an RQ job ID before enqueuing.
    Stores the returned RQ job ID in the database.
    """
    session = SessionLocal(bind=get_engine())
    try:
        if _job_already_enqueued(session, processing_id):
            logger.info("Job %s already enqueued, skipping", processing_id)
            job = (
                session.query(ProcessingJob)
                .filter(ProcessingJob.id == processing_id)
                .first()
            )
            return job.rq_job_id if job else None

        rq_job_id = enqueue_job(processing_id)
        if rq_job_id:
            _store_rq_job_id(session, processing_id, rq_job_id)
        return rq_job_id
    except Exception as exc:
        logger.error("Error in safe enqueue for job %s: %s", processing_id, exc)
        return None
    finally:
        session.close()


def recover_pending_jobs():
    """
    Find jobs in 'pending' status without an RQ job ID (never enqueued)
    and enqueue them. Skips jobs that already have an rq_job_id to prevent
    duplicate enqueues.

    Returns a list of processing IDs that were re-enqueued.
    """
    session = SessionLocal(bind=get_engine())
    re_enqueued = []

    try:
        stuck_jobs = (
            session.query(ProcessingJob)
            .filter(ProcessingJob.status == "pending")
            .filter(ProcessingJob.rq_job_id.is_(None))
            .all()
        )

        for job in stuck_jobs:
            # Double-check: another worker may have enqueued this job
            if _job_already_enqueued(session, job.id):
                continue

            rq_job_id = enqueue_job(job.id)
            if rq_job_id:
                _store_rq_job_id(session, job.id, rq_job_id)
                re_enqueued.append(str(job.id))
                logger.info(
                    "Re-enqueued previously unenqueued job %s as RQ job %s",
                    job.id,
                    rq_job_id,
                )

        return re_enqueued
    except Exception as exc:
        logger.error("Error during pending job recovery: %s", exc)
        return re_enqueued
    finally:
        session.close()


def recover_jobs_ready_for_retry():
    """
    Find jobs in 'pending' status with a next_retry_at that has passed
    and retry_count < max_retries. These are jobs that failed and are due
    for a manual retry (when RQ scheduler is not available or as fallback).

    Returns a list of processing IDs that were re-enqueued.
    """
    session = SessionLocal(bind=get_engine())
    re_enqueued = []

    try:
        now = datetime.now(timezone.utc)
        due_jobs = (
            session.query(ProcessingJob)
            .filter(ProcessingJob.status == "pending")
            .filter(ProcessingJob.next_retry_at.isnot(None))
            .filter(ProcessingJob.next_retry_at <= now)
            .filter(ProcessingJob.retry_count < ProcessingJob.max_retries)
            .all()
        )

        for job in due_jobs:
            if _job_already_enqueued(session, job.id):
                continue

            rq_job_id = enqueue_job(job.id)
            if rq_job_id:
                _store_rq_job_id(session, job.id, rq_job_id)
                re_enqueued.append(str(job.id))
                logger.info(
                    "Re-enqueued job %s for retry %d as RQ job %s",
                    job.id,
                    job.retry_count + 1,
                    rq_job_id,
                )

        return re_enqueued
    except Exception as exc:
        logger.error("Error during retry recovery: %s", exc)
        return re_enqueued
    finally:
        session.close()


def recover_stuck_jobs(timeout_minutes: int = None) -> list[str]:
    """
    Find jobs in 'processing' status whose heartbeat is older than the timeout.
    These are likely from a crashed worker. Mark them as 'pending' for re-processing.

    Returns a list of recovered processing IDs.
    """
    if timeout_minutes is None:
        timeout_minutes = settings.STUCK_JOB_TIMEOUT_MINUTES

    session = SessionLocal(bind=get_engine())
    recovered = []

    try:
        cutoff = datetime.now(timezone.utc) - timedelta(minutes=timeout_minutes)
        stuck_jobs = (
            session.query(ProcessingJob)
            .filter(ProcessingJob.status == "processing")
            .filter(
                (ProcessingJob.last_heartbeat_at < cutoff)
                | (ProcessingJob.last_heartbeat_at.is_(None))
            )
            .all()
        )

        for job in stuck_jobs:
            job.status = "pending"
            job.retry_count = 0
            job.next_retry_at = None
            job.error_message = None
            job.last_heartbeat_at = None
            job.rq_job_id = None  # Clear so it can be re-enqueued
            session.add(job)
            recovered.append(str(job.id))
            logger.info(
                "Recovered stuck job %s (was processing, heartbeat too old) -> pending",
                job.id,
            )

        session.commit()
        return recovered
    except Exception as exc:
        logger.error("Error during stuck job recovery: %s", exc)
        session.rollback()
        return recovered
    finally:
        session.close()


def start_periodic_recovery(stop_event: threading.Event):
    """
    Run periodic recovery in a background thread.

    Runs recover_pending_jobs() and recover_stuck_jobs() every
    PERIODIC_RECOVERY_INTERVAL seconds until stop_event is set.

    This ensures crashed worker jobs are recovered without requiring
    a manual worker restart.
    """
    logger.info("Starting periodic recovery thread (interval: %ds)", PERIODIC_RECOVERY_INTERVAL)
    while not stop_event.is_set():
        try:
            recovered = recover_pending_jobs()
            if recovered:
                logger.info("Periodic recovery: re-enqueued %d pending jobs", len(recovered))

            stuck = recover_stuck_jobs()
            if stuck:
                logger.info("Periodic recovery: recovered %d stuck jobs", len(stuck))
        except Exception as exc:
            logger.error("Periodic recovery error: %s", exc)

        # Wait for the next interval, but check stop_event frequently
        stop_event.wait(timeout=PERIODIC_RECOVERY_INTERVAL)

    logger.info("Periodic recovery thread stopped")


# Retry interval configuration exposed for the worker and tests
def get_retry_intervals() -> list[int]:
    return list(RETRY_INTERVALS)

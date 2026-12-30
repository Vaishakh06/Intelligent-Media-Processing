import logging
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from sqlalchemy.orm import Session

from app.api.dependencies import get_db_session, get_storage_client
from app.api.schemas import (
    AnalysisCheckResult,
    ErrorResponse,
    JobResultsResponse,
    JobStatusResponse,
    UploadResponse,
)
from app.core.storage import StorageClient, compute_sha256, generate_storage_path
from app.config import settings
from app.db.models import ProcessingJob, AnalysisResult, DuplicateRelationship
from app.jobs.rq_queue import enqueue_job_safe

logger = logging.getLogger(__name__)

router = APIRouter()

MAX_FILE_SIZE_BYTES = settings.MAX_FILE_SIZE_MB * 1024 * 1024
ALLOWED_MIME_TYPES = set(settings.ALLOWED_MIME_TYPES)


def _detect_mime_from_content(file_bytes: bytes) -> str:
    """Detect MIME type from actual file content using magic bytes.

    Reads the file header bytes to determine the true file type,
    rather than relying on the filename or client-provided MIME header.
    """
    if file_bytes.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if file_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if file_bytes.startswith(b"RIFF") and file_bytes[8:12] == b"WEBP":
        return "image/webp"

    # Could not determine MIME type from content
    return "application/octet-stream"


def _validate_file(file_bytes: bytes, filename: str) -> str:
    """Validate file size and MIME type from content. Returns detected MIME type."""
    if len(file_bytes) > MAX_FILE_SIZE_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"File size exceeds {settings.MAX_FILE_SIZE_MB} MB limit",
        )

    if len(file_bytes) == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file is empty",
        )

    detected_mime = _detect_mime_from_content(file_bytes)

    if detected_mime not in ALLOWED_MIME_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported file type: {detected_mime}. Allowed: {', '.join(sorted(ALLOWED_MIME_TYPES))}",
        )

    return detected_mime


@router.post("/upload", status_code=status.HTTP_202_ACCEPTED)
async def upload_image(
    file: UploadFile = File(...),
    db: Session = Depends(get_db_session),
    storage: StorageClient = Depends(get_storage_client),
):
    """
    Upload a vehicle image for asynchronous processing.

    - Validates file size (max 10 MB) and MIME type from content.
    - Computes SHA-256 for exact duplicate detection.
    - Stores image in private Supabase Storage bucket.
    - Creates a processing job with status `pending`.
    - Returns the processing ID immediately.
    """
    original_filename = file.filename or "unknown"
    file_bytes = await file.read()

    # Validate file size and content type
    detected_mime = _validate_file(file_bytes, original_filename)

    # Compute SHA-256 for exact duplicate detection
    file_sha256 = compute_sha256(file_bytes)

    # Generate processing ID
    processing_id = uuid.uuid4()

    # Generate storage path
    storage_path = generate_storage_path(original_filename, processing_id)

    # Check for exact duplicate by SHA-256
    existing_job = (
        db.query(ProcessingJob)
        .filter(ProcessingJob.sha256 == file_sha256)
        .first()
    )

    duplicate_of = None
    original_status = None
    if existing_job:
        duplicate_of = existing_job.id
        original_status = existing_job.status
        logger.info(
            "Exact duplicate detected: new job %s matches existing job %s (status: %s)",
            processing_id,
            existing_job.id,
            original_status,
        )

    # Determine duplicate job status based on original job status.
    # If the original is already completed, the duplicate can reference
    # the existing results and does not need reprocessing.
    if original_status == "completed":
        duplicate_status = "completed"
    else:
        # pending, failed, or any other status -> queue for processing
        duplicate_status = "pending"

    # Upload to storage first
    try:
        storage.upload(storage_path, file_bytes, detected_mime)
    except Exception as exc:
        logger.error("Storage upload failed for job %s: %s", processing_id, exc)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to store uploaded image. Please try again.",
        ) from exc

    # Create database record
    try:
        job = ProcessingJob(
            id=processing_id,
            original_filename=original_filename,
            storage_path=storage_path,
            file_size=len(file_bytes),
            mime_type=detected_mime,
            sha256=file_sha256,
            status=duplicate_status,
            retry_count=0,
            max_retries=settings.MAX_RETRIES,
            retry_delay_seconds=settings.RETRY_DELAY_SECONDS,
            created_at=datetime.now(timezone.utc),
        )
        db.add(job)

        # Record duplicate relationship if exact match found
        if duplicate_of is not None:
            rel = DuplicateRelationship(
                id=uuid.uuid4(),
                job_id=processing_id,
                duplicate_job_id=duplicate_of,
                duplicate_type="exact",
                similarity_score=1.0,
                created_at=datetime.now(timezone.utc),
            )
            db.add(rel)

        db.commit()
        db.refresh(job)
    except Exception as exc:
        # Database failed after storage upload — clean up orphaned file
        logger.error("Database insert failed for job %s: %s", processing_id, exc)
        try:
            storage.delete(storage_path)
        except Exception as delete_exc:
            logger.error(
                "Failed to delete orphaned file %s after DB failure: %s",
                storage_path,
                delete_exc,
            )
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create processing job. Please try again.",
        ) from exc

    logger.info("Upload completed: job %s, file %s, size %d bytes", processing_id, original_filename, len(file_bytes))

    # Enqueue the job for background processing (skip if duplicate of completed job)
    rq_job_id = None
    if duplicate_status == "pending":
        rq_job_id = enqueue_job_safe(processing_id)
        if rq_job_id is None:
            # Enqueue failed — job remains in 'pending' status for recovery
            logger.warning(
                "Job %s: Redis enqueue failed. Job remains pending for recovery.",
                processing_id,
            )

    return {
        "processing_id": str(processing_id),
        "status": duplicate_status,
        "message": "Image uploaded successfully. Processing queued.",
        "duplicate_of": str(duplicate_of) if duplicate_of else None,
    }


def _get_job_or_404(db: Session, processing_id: str) -> ProcessingJob:
    """Fetch a job by ID or raise 404."""
    try:
        job_uuid = uuid.UUID(processing_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid processing ID format: {processing_id}",
        )

    job = db.query(ProcessingJob).filter(ProcessingJob.id == job_uuid).first()
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Processing job not found: {processing_id}",
        )
    return job


@router.get("/status/{processing_id}", response_model=JobStatusResponse)
async def get_job_status(
    processing_id: str,
    db: Session = Depends(get_db_session),
):
    """
    Get the processing status of a job.

    Returns the current status, timestamps, and retry information.
    Progress percentage is not returned because it is not tracked per-check.
    """
    job = _get_job_or_404(db, processing_id)

    return JobStatusResponse(
        processing_id=str(job.id),
        status=job.status,
        created_at=job.created_at,
        started_at=job.started_at,
        completed_at=job.completed_at,
        failed_at=job.failed_at,
        retry_count=job.retry_count,
        max_retries=job.max_retries,
        error_message=job.error_message,
        next_retry_at=job.next_retry_at,
    )


@router.get("/results/{processing_id}", response_model=JobResultsResponse)
async def get_job_results(
    processing_id: str,
    db: Session = Depends(get_db_session),
):
    """
    Get all structured analysis results for a completed job.

    Returns check names, outcomes, measurements, confidence scores, and
    limitations for each analysis check.

    - If the job is still pending/processing, returns an empty checks dict
      with the current status.
    - If the job failed, returns the error message and empty checks.
    - If the job completed, returns all analysis results.
    """
    job = _get_job_or_404(db, processing_id)

    # If not completed, return status-only response
    if job.status != "completed":
        return JobResultsResponse(
            processing_id=str(job.id),
            status=job.status,
            checks={},
            summary={
                "message": f"Job is {job.status}. Results not yet available.",
                "total_checks": 0,
                "completed_checks": 0,
            },
        )

    # If this job is an exact duplicate of another job, return the
    # original job's analysis results instead (same structured output,
    # but processing_id stays as the requested duplicate ID).
    results_job_id = job.id
    duplicate_rel = (
        db.query(DuplicateRelationship)
        .filter(DuplicateRelationship.job_id == job.id)
        .filter(DuplicateRelationship.duplicate_type == "exact")
        .first()
    )
    if duplicate_rel is not None:
        results_job_id = duplicate_rel.duplicate_job_id

    # Fetch all analysis results
    results = (
        db.query(AnalysisResult)
        .filter(AnalysisResult.job_id == results_job_id)
        .all()
    )

    checks = {}
    for ar in results:
        details = dict(ar.check_result.get("details", {}))
        outcome = ar.check_result.get("outcome", "unknown")
        if duplicate_rel is not None and ar.check_name == "duplicate_exact":
            outcome = "exact_duplicate"
            details["is_duplicate"] = True
            details["duplicate_of"] = str(duplicate_rel.duplicate_job_id)

        checks[ar.check_name] = AnalysisCheckResult(
            check_name=ar.check_name,
            outcome=outcome,
            score=ar.check_result.get("score"),
            confidence=ar.confidence,
            details=details,
        )

    # Build summary
    total = len(checks)
    completed = sum(1 for c in checks.values() if c.outcome != "error")

    return JobResultsResponse(
        processing_id=str(job.id),
        status=job.status,
        checks=checks,
        summary={
            "message": "Analysis completed",
            "total_checks": total,
            "completed_checks": completed,
            "failed_checks": total - completed,
        },
    )


@router.get("/health")
async def health():
    return {"status": "ok"}

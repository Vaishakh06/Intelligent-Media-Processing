"""Pydantic response schemas for the Intelligent Media Processing Pipeline API."""

from datetime import datetime
from typing import Any, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


# ---------------------------------------------------------------------------
# Upload response
# ---------------------------------------------------------------------------

class UploadResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    processing_id: str = Field(..., description="Unique processing job ID")
    status: str = Field(..., description="Current processing status")
    message: str = Field(..., description="Human-readable status message")
    duplicate_of: Optional[str] = Field(
        None, description="ID of original job if this is an exact duplicate"
    )


# ---------------------------------------------------------------------------
# Status response
# ---------------------------------------------------------------------------

class JobStatusResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    processing_id: str = Field(..., description="Unique processing job ID")
    status: str = Field(..., description="Current processing status")
    created_at: Optional[datetime] = Field(
        None, description="Job creation timestamp"
    )
    started_at: Optional[datetime] = Field(
        None, description="When processing started"
    )
    completed_at: Optional[datetime] = Field(
        None, description="When processing completed"
    )
    failed_at: Optional[datetime] = Field(
        None, description="When processing failed"
    )
    retry_count: int = Field(0, description="Number of retry attempts")
    max_retries: int = Field(3, description="Maximum retry attempts")
    error_message: Optional[str] = Field(
        None, description="Failure reason if status is 'failed'"
    )
    next_retry_at: Optional[datetime] = Field(
        None, description="Next scheduled retry time"
    )


# ---------------------------------------------------------------------------
# Analysis check result
# ---------------------------------------------------------------------------

class AnalysisCheckResult(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    check_name: str = Field(..., description="Name of the analysis check")
    outcome: str = Field(..., description="Outcome of the check")
    score: Optional[float] = Field(
        None, description="Numeric score where applicable"
    )
    confidence: Optional[float] = Field(
        None, description="Confidence score (0-1)"
    )
    details: dict[str, Any] = Field(
        default_factory=dict, description="Structured check details including limitations"
    )


# ---------------------------------------------------------------------------
# Results response
# ---------------------------------------------------------------------------

class JobResultsResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    processing_id: str = Field(..., description="Unique processing job ID")
    status: str = Field(..., description="Current processing status")
    checks: dict[str, AnalysisCheckResult] = Field(
        default_factory=dict, description="Analysis results by check name"
    )
    summary: dict[str, Any] = Field(
        default_factory=dict, description="Summary of all checks"
    )


# ---------------------------------------------------------------------------
# Error response
# ---------------------------------------------------------------------------

class ErrorResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    detail: str = Field(..., description="Error message")
    processing_id: Optional[str] = Field(
        None, description="Processing ID if applicable"
    )

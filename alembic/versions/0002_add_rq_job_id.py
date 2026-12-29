"""Add rq_job_id column to processing_jobs

Revision ID: 0002_add_rq_job_id
Revises: 0001_initial
Create Date: 2026-12-29 13:00:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "0002_add_rq_job_id"
down_revision: Union[str, None] = "0001_initial"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "processing_jobs",
        sa.Column("rq_job_id", sa.String(length=100), nullable=True),
    )
    op.create_index("ix_processing_jobs_rq_job_id", "processing_jobs", ["rq_job_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_processing_jobs_rq_job_id", table_name="processing_jobs")
    op.drop_column("processing_jobs", "rq_job_id")

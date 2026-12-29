from typing import Generator

from fastapi import Depends
from sqlalchemy.orm import Session

from app.db.database import get_engine, SessionLocal


def get_db_session() -> Generator[Session, None, None]:
    """Yield a SQLAlchemy session and close it after use."""
    session = SessionLocal(bind=get_engine())
    try:
        yield session
    finally:
        session.close()


def get_storage_client():
    """Yield a Supabase Storage client instance."""
    from app.core.storage import StorageClient
    return StorageClient()

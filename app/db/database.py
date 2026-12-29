from app.db.models import create_engine_from_config, SessionLocal, Base


def get_engine():
    return create_engine_from_config()


def get_session():
    return SessionLocal(bind=get_engine())


def init_db():
    """Create all tables defined in SQLAlchemy models."""
    engine = get_engine()
    Base.metadata.create_all(bind=engine)

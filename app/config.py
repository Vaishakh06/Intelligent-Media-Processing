from pydantic import field_validator
from pydantic_settings import BaseSettings
import json


class Settings(BaseSettings):
    # Application
    APP_NAME: str = "Intelligent Media Processing Pipeline"
    DEBUG: bool = False

    # Supabase PostgreSQL
    DATABASE_URL: str = ""

    # Supabase Storage
    SUPABASE_URL: str = ""
    SUPABASE_SERVICE_ROLE_KEY: str = ""
    SUPABASE_STORAGE_BUCKET: str = "vehicle-images"

    # Redis (RQ)
    REDIS_URL: str = "redis://localhost:6379/0"

    # Security
    MAX_FILE_SIZE_MB: int = 10
    ALLOWED_MIME_TYPES: list[str] = ["image/jpeg", "image/png", "image/webp"]

    # Duplicate detection
    DUPLICATE_SIMILARITY_THRESHOLD: float = 0.85

    # Retry configuration
    MAX_RETRIES: int = 3
    RETRY_DELAY_SECONDS: int = 60

    # Stuck job recovery
    STUCK_JOB_TIMEOUT_MINUTES: int = 10

    @field_validator("ALLOWED_MIME_TYPES", mode="before")
    @classmethod
    def parse_mime_types(cls, v):
        if isinstance(v, str):
            try:
                return json.loads(v)
            except json.JSONDecodeError:
                return [x.strip() for x in v.split(",") if x.strip()]
        return v

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"


settings = Settings()

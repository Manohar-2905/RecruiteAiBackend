from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    database_url: str
    migration_database_url: str | None = None
    secret_key: str = Field(min_length=32)
    frontend_origin: str = "http://localhost:5173"
    cookie_secure: bool = True
    issuer: str = "defitex-recruitai"
    audience: str = "defitex-web"
    access_seconds: int = 600
    refresh_seconds: int = 604800
    openai_api_key: str = Field(default="", repr=False)
    openai_model: str = ""
    google_api_key: str = Field(default="", repr=False)
    google_model: str = ""
    pinecone_api_key: str = Field(default="", repr=False)
    pinecone_index: str = ""
    embedding_provider: Literal["openai", "google"] = "google"
    embedding_model: str = ""
    embedding_dimensions: int = Field(default=1536, ge=1, le=65536)
    retrieval_threshold: float = Field(default=0.65, ge=-1, le=1)
    google_client_id: str = ""
    google_client_secret: str = Field(default="", repr=False)
    google_redirect_uri: str = "http://localhost:5173/api/v1/auth/google/callback"
    cloudinary_cloud_name: str = ""
    cloudinary_api_key: str = ""
    cloudinary_api_secret: str = Field(default="", repr=False)
    cloudinary_folder: str = "defitex-recruitai"
    provider_timeout: float = Field(default=20, ge=1, le=60)
    ai_primary_provider: Literal["openai", "google"] = "openai"

    @field_validator("database_url", "migration_database_url")
    @classmethod
    def postgres_only(cls, value: str | None) -> str | None:
        if value is not None and not value.startswith("postgresql+psycopg://"):
            raise ValueError("PostgreSQL with psycopg is required")
        return value


@lru_cache
def settings() -> Settings:
    return Settings()

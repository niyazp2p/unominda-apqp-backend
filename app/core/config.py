from typing import Any, List
from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    PROJECT_NAME: str = "Uno Minda APQP Enterprise"
    API_V1_STR: str = "/api/v1"

    # Database (Neon PostgreSQL + asyncpg)
    DATABASE_URL: str

    # CORS
    BACKEND_CORS_ORIGINS: List[str] = ["*"]

    # JWT Authentication
    SECRET_KEY: str
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 1440

    # Redis / In-Memory Fallback ("memory://" disables external Redis)
    REDIS_URL: str = "memory://"

    # Email Notifications
    RESEND_API_KEY: str 
    EMAIL_FROM: str 

    # Cloudinary CAD & Engineering Document Vault
    CLOUDINARY_CLOUD_NAME: str = ""
    CLOUDINARY_API_KEY: str = ""
    CLOUDINARY_API_SECRET: str = ""
    CLOUDINARY_BASE_FOLDER: str = "unominda-apqp"
    CAD_MAX_FILE_SIZE_MB: int = 250
    CAD_SIGNED_URL_TTL_SECONDS: int = 900
    CAD_ALLOWED_EXTENSIONS: str = (
        "step,stp,iges,igs,dwg,dxf,catpart,catproduct,prt,asm,sldprt,sldasm,x_t,x_b,pdf,zip"
    )
    PLANT_STORAGE_QUOTA_GB: float = 25.0

    @field_validator("DATABASE_URL", mode="before")
    @classmethod
    def sanitize_asyncpg_url(cls, v: Any) -> str:
        if not isinstance(v, str):
            return v
        url = v.strip()
        if url.startswith("postgres://"):
            url = "postgresql+asyncpg://" + url[len("postgres://") :]
        elif url.startswith("postgresql://") and "+asyncpg" not in url:
            url = "postgresql+asyncpg://" + url[len("postgresql://") :]

        # asyncpg requires ssl=require instead of sslmode=require and rejects channel_binding
        url = url.replace("sslmode=require", "ssl=require")
        url = url.replace("&channel_binding=require", "").replace("?channel_binding=require&", "?")
        if url.endswith("?channel_binding=require"):
            url = url[: -len("?channel_binding=require")]
        return url

    @field_validator("BACKEND_CORS_ORIGINS", mode="before")
    @classmethod
    def parse_cors_origins(cls, v: Any) -> List[str]:
        if isinstance(v, str):
            raw = v.strip()
            if raw.startswith("["):
                import json
                return json.loads(raw)
            return [origin.strip() for origin in raw.split(",") if origin.strip()]
        return v

    @property
    def allowed_cad_extensions_set(self) -> set[str]:
        return {
            ext.strip().lower().lstrip(".")
            for ext in self.CAD_ALLOWED_EXTENSIONS.split(",")
            if ext.strip()
        }

    model_config = SettingsConfigDict(env_file=".env", case_sensitive=True, extra="ignore")


settings = Settings()
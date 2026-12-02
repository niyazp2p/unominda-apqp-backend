from typing import List, Optional
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    PROJECT_NAME: str = "Uno Minda APQP Enterprise"
    API_V1_STR: str = "/api/v1"

    # Database
    DATABASE_URL: str

    # JWT Authentication
    SECRET_KEY: str
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 1440

    # Redis / Celery
    REDIS_URL: str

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

    @property
    def allowed_cad_extensions_set(self) -> set[str]:
        return {
            ext.strip().lower().lstrip(".")
            for ext in self.CAD_ALLOWED_EXTENSIONS.split(",")
            if ext.strip()
        }

    model_config = SettingsConfigDict(env_file=".env", case_sensitive=True, extra="ignore")


settings = Settings()
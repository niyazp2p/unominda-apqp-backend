import hashlib
import re
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Tuple

from fastapi import HTTPException, status

from app.core.config import settings


IMAGE_PREVIEW_EXTENSIONS = {"pdf", "png", "jpg", "jpeg", "webp"}


class CloudinaryService:
    """
    Cryptographic signing, deterministic folder path generation, and secure
    delivery service for Uno Minda CAD & Engineering binaries on Cloudinary.
    """

    @staticmethod
    def ensure_configured() -> None:
        if (
            not settings.CLOUDINARY_CLOUD_NAME
            or not settings.CLOUDINARY_API_KEY
            or not settings.CLOUDINARY_API_SECRET
        ):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=(
                    "Cloudinary CAD Vault credentials are not configured. "
                    "Set CLOUDINARY_CLOUD_NAME, CLOUDINARY_API_KEY, and CLOUDINARY_API_SECRET in .env."
                ),
            )

    @staticmethod
    def slugify(value: str, fallback: str = "item") -> str:
        cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", value.strip())
        cleaned = re.sub(r"-{2,}", "-", cleaned).strip("-._")
        return cleaned[:80] if cleaned else fallback

    @classmethod
    def build_product_folder_path(
        cls,
        plant_location: str,
        project_code: str,
        product_code: str,
        product_name: str,
    ) -> str:
        base = settings.CLOUDINARY_BASE_FOLDER.strip("/")
        plant = cls.slugify(plant_location.upper(), "BWL")
        proj = cls.slugify(project_code.upper(), "PRJ")
        prod_slug = cls.slugify(f"{product_code}_{product_name}", product_code)
        return f"{base}/{plant}/{proj}/{prod_slug}"

    @classmethod
    def build_part_folder_path(
        cls,
        product_folder_path: str,
        part_number: str,
        part_name: str,
    ) -> str:
        part_slug = cls.slugify(f"{part_number}_{part_name}", part_number)
        return f"{product_folder_path.rstrip('/')}/parts/{part_slug}"

    @classmethod
    def parse_and_validate_filename(cls, file_name: str, file_size_bytes: int) -> Tuple[str, str, str]:
        """
        Validates file extension and size against policy.
        Returns (normalized_stem, cad_format_upper, cloudinary_resource_type).
        """
        max_bytes = settings.CAD_MAX_FILE_SIZE_MB * 1024 * 1024
        if file_size_bytes > max_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=f"CAD file exceeds maximum allowed size of {settings.CAD_MAX_FILE_SIZE_MB} MB.",
            )

        path_obj = Path(file_name.strip())
        ext = path_obj.suffix.lower().lstrip(".")
        if not ext or ext not in settings.allowed_cad_extensions_set:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Unsupported CAD/document extension '.{ext}'. "
                    f"Allowed formats: {', '.join(sorted(settings.allowed_cad_extensions_set))}"
                ),
            )

        # Strip trailing revision markers like _Rev01 or -Rev-02 so revision tracking groups cleanly
        raw_stem = path_obj.stem
        normalized_stem = re.sub(
            r"([_-]?rev[_-]?\d+)$", "", raw_stem, flags=re.IGNORECASE
        ).strip("_- ")
        if not normalized_stem:
            normalized_stem = raw_stem

        resource_type = "image" if ext in IMAGE_PREVIEW_EXTENSIONS else "raw"
        return normalized_stem.lower(), ext.upper(), resource_type

    @staticmethod
    def generate_api_signature(params_to_sign: Dict[str, Any]) -> str:
        """
        Computes Cloudinary's canonical SHA-1/SHA-256 parameter signature:
        Sorted `key=value` pairs joined by '&' + CLOUDINARY_API_SECRET.
        """
        filtered = {
            k: str(v)
            for k, v in params_to_sign.items()
            if v is not None and v != "" and k not in {"file", "api_key", "resource_type", "signature"}
        }
        canonical = "&".join(f"{k}={filtered[k]}" for k in sorted(filtered.keys()))
        payload = f"{canonical}{settings.CLOUDINARY_API_SECRET}".encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    @classmethod
    def create_signed_upload_payload(
        cls,
        target_folder: str,
        file_name: str,
        revision_label: str,
        resource_type: str,
    ) -> Dict[str, Any]:
        cls.ensure_configured()

        path_obj = Path(file_name.strip())
        ext = path_obj.suffix.lower().lstrip(".")
        stem_slug = cls.slugify(path_obj.stem, "cad_asset")
        rev_slug = cls.slugify(revision_label, "Rev-01")
        short_uid = uuid.uuid4().hex[:8]

        # Raw assets preserve extension in public_id so downloaded filenames stay intact
        if resource_type == "raw":
            public_id = f"{rev_slug}_{stem_slug}_{short_uid}.{ext}"
        else:
            public_id = f"{rev_slug}_{stem_slug}_{short_uid}"

        timestamp = int(time.time())
        delivery_type = "upload"

        sign_params = {
            "folder": target_folder,
            "public_id": public_id,
            "timestamp": timestamp,
            "type": delivery_type,
        }
        signature = cls.generate_api_signature(sign_params)

        upload_url = (
            f"https://api.cloudinary.com/v1_1/"
            f"{settings.CLOUDINARY_CLOUD_NAME}/{resource_type}/upload"
        )

        return {
            "upload_url": upload_url,
            "cloud_name": settings.CLOUDINARY_CLOUD_NAME,
            "api_key": settings.CLOUDINARY_API_KEY,
            "timestamp": timestamp,
            "signature": signature,
            "folder": target_folder,
            "public_id": f"{target_folder}/{public_id}",
            "resource_type": resource_type,
            "delivery_type": delivery_type,
        }

    @classmethod
    def verify_cloudinary_callback(
        cls,
        public_id: str,
        version: str | None,
        signature: str | None,
    ) -> None:
        """
        Verifies authenticity of Cloudinary upload response when signature is supplied.
        Cloudinary signs `public_id=<id>&version=<ver><api_secret>` using SHA-1.
        """
        if not signature or not version:
            return
        canonical = f"public_id={public_id}&version={version}{settings.CLOUDINARY_API_SECRET}"
        expected_sha1 = hashlib.sha1(canonical.encode("utf-8")).hexdigest()
        expected_sha256 = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        if signature not in {expected_sha1, expected_sha256}:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid Cloudinary upload signature.",
            )

    @classmethod
    def build_download_url(
        cls,
        secure_url: str,
        file_name: str,
        resource_type: str,
    ) -> Tuple[str, int]:
        """
        Returns a clean download URL with attachment disposition for image/PDF assets
        and direct CDN delivery for raw CAD binaries.
        """
        ttl = settings.CAD_SIGNED_URL_TTL_SECONDS
        if resource_type == "image" and "/upload/" in secure_url:
            safe_attachment = cls.slugify(Path(file_name).stem, "drawing")
            download_url = secure_url.replace(
                "/upload/", f"/upload/fl_attachment:{safe_attachment}/", 1
            )
            return download_url, ttl
        return secure_url, ttl
import uuid
from datetime import datetime
from typing import Dict, List, Literal, Optional
from pydantic import BaseModel, Field, model_validator


CadCategory = Literal["PRODUCT", "PART"]
CadSubFolder = Literal[
    "product_cad", "3d_models", "2d_drawings", "validation_reports"
]
CadPartType = Literal[
    "3D_COMPONENT", "SUB_ASSEMBLY", "SHEET_METAL", "PLASTIC_MOLD", "BOUGHT_OUT"
]
CadDocStatus = Literal["DRAFT", "UNDER_REVIEW", "RELEASED", "OBSOLETE"]


# ---------------------------------------------------------------------------
# Product & Child Part Folder Creation Schemas
# ---------------------------------------------------------------------------


class CadProductCreateRequest(BaseModel):
    product_code: Optional[str] = Field(
        default=None,
        max_length=30,
        description="Optional unique product folder code (auto-generated as PRD-001 if omitted)",
    )
    product_name: str = Field(..., min_length=2, max_length=200)
    umkl_code: Optional[str] = Field(default=None, max_length=100)
    customer_product_number: Optional[str] = Field(default=None, max_length=100)
    description: Optional[str] = Field(default=None, max_length=1000)


class CadPartCreateRequest(BaseModel):
    part_number: str = Field(..., min_length=1, max_length=100)
    part_name: str = Field(..., min_length=2, max_length=200)
    part_type: CadPartType = Field(default="3D_COMPONENT")
    description: Optional[str] = Field(default=None, max_length=1000)
    assigned_engineer_id: Optional[uuid.UUID] = None


# ---------------------------------------------------------------------------
# Direct-to-Cloudinary Signed Upload & Commit Schemas
# ---------------------------------------------------------------------------


class CadSignUploadRequest(BaseModel):
    category: CadCategory
    product_id: uuid.UUID
    part_id: Optional[uuid.UUID] = Field(
        default=None,
        description="Required when category == 'PART'; must be null when category == 'PRODUCT'",
    )
    sub_folder: CadSubFolder = Field(default="3d_models")
    file_name: str = Field(..., min_length=3, max_length=255)
    file_size_bytes: int = Field(..., gt=0)
    sha256_checksum: Optional[str] = Field(
        default=None,
        min_length=64,
        max_length=64,
        description="Optional client-side SHA-256 hex digest for duplicate detection",
    )

    @model_validator(mode="after")
    def validate_category_and_part(self) -> "CadSignUploadRequest":
        if self.category == "PRODUCT" and self.part_id is not None:
            raise ValueError("part_id must be omitted when category is 'PRODUCT'.")
        if self.category == "PART" and self.part_id is None:
            raise ValueError("part_id is required when category is 'PART'.")
        return self


class DuplicateCadWarningOut(BaseModel):
    doc_id: uuid.UUID
    doc_code: str
    file_name: str
    revision_label: str
    uploaded_at: datetime


class CadSignUploadResponse(BaseModel):
    upload_url: str
    cloud_name: str
    api_key: str
    timestamp: int
    signature: str
    folder: str
    public_id: str
    resource_type: str
    delivery_type: str
    next_revision_number: int
    next_revision_label: str
    duplicate_match: Optional[DuplicateCadWarningOut] = None


class CadCommitUploadRequest(BaseModel):
    category: CadCategory
    product_id: uuid.UUID
    part_id: Optional[uuid.UUID] = None
    sub_folder: CadSubFolder = Field(default="3d_models")
    file_name: str = Field(..., min_length=3, max_length=255)
    file_size_bytes: int = Field(..., gt=0)
    sha256_checksum: Optional[str] = Field(default=None, max_length=64)

    # Cloudinary Upload Response Fields
    cloudinary_public_id: str = Field(..., min_length=3, max_length=500)
    cloudinary_resource_type: Literal["raw", "image", "auto"] = Field(default="raw")
    cloudinary_secure_url: str = Field(..., min_length=10, max_length=600)
    cloudinary_version: Optional[str] = Field(default=None, max_length=40)
    cloudinary_signature: Optional[str] = Field(
        default=None,
        description="Signature returned by Cloudinary upload API for server verification",
    )

    # APQP Governance & Cross-Links
    gate_number: int = Field(default=2, ge=1, le=4)
    linked_requirement_id: Optional[uuid.UUID] = None
    linked_dmp_activity_id: Optional[uuid.UUID] = None
    remarks: Optional[str] = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def validate_category_and_part(self) -> "CadCommitUploadRequest":
        if self.category == "PRODUCT" and self.part_id is not None:
            raise ValueError("part_id must be null when category is 'PRODUCT'.")
        if self.category == "PART" and self.part_id is None:
            raise ValueError("part_id is required when category is 'PART'.")
        return self


# ---------------------------------------------------------------------------
# Document Serialization, Status Transitions & Signed Download
# ---------------------------------------------------------------------------


class CadDocumentOut(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    category: str
    product_id: uuid.UUID
    product_code: str
    product_name: str
    part_id: Optional[uuid.UUID] = None
    part_number: Optional[str] = None
    part_name: Optional[str] = None
    sub_folder: str
    doc_code: str
    file_name: str
    cad_format: str
    revision_number: int
    revision_label: str
    is_latest_revision: bool
    status: str
    gate_number: int
    file_size_bytes: int
    sha256_checksum: Optional[str] = None
    cloudinary_public_id: str
    cloudinary_resource_type: str
    uploaded_by_id: uuid.UUID
    uploaded_by_name: str
    approved_by_id: Optional[uuid.UUID] = None
    approved_by_name: Optional[str] = None
    approved_at: Optional[datetime] = None
    linked_requirement_id: Optional[uuid.UUID] = None
    linked_dmp_activity_id: Optional[uuid.UUID] = None
    remarks: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class PaginatedCadDocumentsResponse(BaseModel):
    items: List[CadDocumentOut]
    total: int
    page: int
    page_size: int
    total_pages: int


class CadStatusUpdateRequest(BaseModel):
    status: CadDocStatus
    remarks: Optional[str] = Field(default=None, max_length=1000)


class CadLinkUpdateRequest(BaseModel):
    linked_requirement_id: Optional[uuid.UUID] = None
    linked_dmp_activity_id: Optional[uuid.UUID] = None
    remarks: Optional[str] = Field(default=None, max_length=1000)


class CadSignedDownloadResponse(BaseModel):
    doc_id: uuid.UUID
    doc_code: str
    file_name: str
    cad_format: str
    revision_label: str
    download_url: str
    expires_in_seconds: int


# ---------------------------------------------------------------------------
# Folder-Wise Product -> Part Tree Schemas
# ---------------------------------------------------------------------------


class CadPartTreeNode(BaseModel):
    id: uuid.UUID
    product_id: uuid.UUID
    part_number: str
    part_name: str
    part_type: str
    cloudinary_folder_path: str
    assigned_engineer_id: Optional[uuid.UUID] = None
    assigned_engineer_name: Optional[str] = None
    sub_folders: List[str] = ["3d_models", "2d_drawings", "validation_reports"]
    document_count: int = 0
    latest_revision_count: int = 0
    total_size_bytes: int = 0
    created_at: datetime


class CadProductTreeNode(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    product_code: str
    product_name: str
    umkl_code: Optional[str] = None
    customer_product_number: Optional[str] = None
    cloudinary_folder_path: str
    product_level_doc_count: int = 0
    total_doc_count: int = 0
    total_size_bytes: int = 0
    parts: List[CadPartTreeNode] = Field(default_factory=list)
    created_at: datetime


class ProjectCadTreeResponse(BaseModel):
    project_id: uuid.UUID
    project_code: str
    plant_location: str
    customer_name: str
    model_name: str
    root_cloudinary_path: str
    total_products: int
    total_parts: int
    total_documents: int
    total_storage_bytes: int
    cached: bool = False
    products: List[CadProductTreeNode] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Storage Analytics Roll-Up Schemas
# ---------------------------------------------------------------------------


class StorageBucketMetric(BaseModel):
    key: str
    label: str
    file_count: int
    total_bytes: int
    total_mb: float
    percentage_of_used: float


class ProjectStorageUsageOut(BaseModel):
    project_id: uuid.UUID
    project_code: str
    customer_name: str
    model_name: str
    plant_location: str
    product_count: int
    part_count: int
    file_count: int
    total_bytes: int
    total_mb: float


class StorageAnalyticsResponse(BaseModel):
    plant_scope: str
    total_files: int
    latest_revision_files: int
    archived_revision_files: int
    total_used_bytes: int
    total_used_mb: float
    total_used_gb: float
    quota_gb: float
    quota_used_percentage: float
    by_category: List[StorageBucketMetric]
    by_format: List[StorageBucketMetric]
    by_plant: List[StorageBucketMetric]
    by_status: List[StorageBucketMetric]
    top_projects: List[ProjectStorageUsageOut]
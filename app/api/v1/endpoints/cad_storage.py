import uuid
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import require_permission, verify_plant_access
from app.core.database import get_db
from app.core.rate_limiter import api_rate_limiter
from app.models.apqp import Project
from app.models.cad_storage import CadDocument, CadPart, CadProduct
from app.models.identity import User
from app.schemas.cad_storage import (
    CadCommitUploadRequest,
    CadDocumentOut,
    CadLinkUpdateRequest,
    CadPartCreateRequest,
    CadPartTreeNode,
    CadProductCreateRequest,
    CadProductTreeNode,
    CadSignedDownloadResponse,
    CadSignUploadRequest,
    CadSignUploadResponse,
    CadStatusUpdateRequest,
    PaginatedCadDocumentsResponse,
    ProjectCadTreeResponse,
    StorageAnalyticsResponse,
)
from app.services.cad_vault_service import CadVaultService

router = APIRouter(
    tags=["CAD & Product Document Vault"],
    dependencies=[Depends(api_rate_limiter)],
)


async def _get_project_with_plant_check(
    db: AsyncSession,
    project_id: uuid.UUID,
    user: User,
) -> Project:
    project = (
        await db.execute(select(Project).where(Project.id == project_id))
    ).scalar_one_or_none()
    if not project:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="APQP Project not found.",
        )
    verify_plant_access(user, project.plant_location)
    return project


async def _get_document_with_plant_check(
    db: AsyncSession,
    doc_id: uuid.UUID,
    user: User,
) -> CadDocument:
    stmt = (
        select(CadDocument)
        .options(
            selectinload(CadDocument.project),
            selectinload(CadDocument.product),
            selectinload(CadDocument.part),
            selectinload(CadDocument.uploaded_by),
            selectinload(CadDocument.approved_by),
        )
        .where(
            CadDocument.id == doc_id,
            CadDocument.is_deleted.is_(False),
        )
    )
    doc = (await db.execute(stmt)).scalar_one_or_none()
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="CAD document not found.",
        )
    verify_plant_access(user, doc.project.plant_location)
    return doc


# ---------------------------------------------------------------------------
# 1. Folder-Wise Product -> Part Tree & Folder Creation
# ---------------------------------------------------------------------------


@router.get(
    "/projects/{project_id}/cad/tree",
    response_model=ProjectCadTreeResponse,
)
async def get_project_cad_folder_tree(
    project_id: uuid.UUID,
    refresh: bool = Query(default=False, description="Bypass Redis cache"),
    current_user: User = Depends(require_permission("cad:read")),
    db: AsyncSession = Depends(get_db),
) -> ProjectCadTreeResponse:
    """
    Returns the complete Redis-accelerated Project -> Product -> Child Part folder hierarchy
    with document counts and storage byte totals.
    """
    project = await _get_project_with_plant_check(db, project_id, current_user)
    return await CadVaultService.get_project_cad_tree(
        db=db, project=project, bypass_cache=refresh
    )


@router.post(
    "/projects/{project_id}/cad/products",
    response_model=CadProductTreeNode,
    status_code=status.HTTP_201_CREATED,
)
async def create_product_folder(
    project_id: uuid.UUID,
    payload: CadProductCreateRequest,
    current_user: User = Depends(require_permission("cad:upload")),
    db: AsyncSession = Depends(get_db),
) -> CadProductTreeNode:
    """Creates a top-level PRODUCT category folder inside the project's CAD vault."""
    project = await _get_project_with_plant_check(db, project_id, current_user)
    product = await CadVaultService.create_product_folder(
        db=db, project=project, payload=payload, actor=current_user
    )
    return CadProductTreeNode(
        id=product.id,
        project_id=product.project_id,
        product_code=product.product_code,
        product_name=product.product_name,
        umkl_code=product.umkl_code,
        customer_product_number=product.customer_product_number,
        cloudinary_folder_path=product.cloudinary_folder_path,
        product_level_doc_count=0,
        total_doc_count=0,
        total_size_bytes=0,
        parts=[],
        created_at=product.created_at,
    )


@router.post(
    "/projects/{project_id}/cad/products/{product_id}/parts",
    response_model=CadPartTreeNode,
    status_code=status.HTTP_201_CREATED,
)
async def create_child_part_folder(
    project_id: uuid.UUID,
    product_id: uuid.UUID,
    payload: CadPartCreateRequest,
    current_user: User = Depends(require_permission("cad:upload")),
    db: AsyncSession = Depends(get_db),
) -> CadPartTreeNode:
    """
    Creates a PART category folder strictly nested under a parent Product folder.
    """
    project = await _get_project_with_plant_check(db, project_id, current_user)
    part = await CadVaultService.create_part_folder(
        db=db,
        project=project,
        product_id=product_id,
        payload=payload,
        actor=current_user,
    )
    return CadPartTreeNode(
        id=part.id,
        product_id=part.product_id,
        part_number=part.part_number,
        part_name=part.part_name,
        part_type=part.part_type,
        cloudinary_folder_path=part.cloudinary_folder_path,
        assigned_engineer_id=part.assigned_engineer_id,
        document_count=0,
        latest_revision_count=0,
        total_size_bytes=0,
        created_at=part.created_at,
    )


# ---------------------------------------------------------------------------
# 2. Direct Browser-to-Cloudinary Signed Upload & Commit
# ---------------------------------------------------------------------------


@router.post(
    "/projects/{project_id}/cad/sign-upload",
    response_model=CadSignUploadResponse,
)
async def sign_cad_upload(
    project_id: uuid.UUID,
    payload: CadSignUploadRequest,
    current_user: User = Depends(require_permission("cad:upload")),
    db: AsyncSession = Depends(get_db),
) -> CadSignUploadResponse:
    """
    Validates RBAC, plant access, extension/size limits, and SHA-256 duplicate status,
    then issues a short-lived SHA-256 Cloudinary signature for direct browser upload.
    """
    project = await _get_project_with_plant_check(db, project_id, current_user)
    return await CadVaultService.prepare_signed_upload(
        db=db, project=project, payload=payload
    )


@router.post(
    "/projects/{project_id}/cad/commit",
    response_model=CadDocumentOut,
    status_code=status.HTTP_201_CREATED,
)
async def commit_cad_upload(
    project_id: uuid.UUID,
    payload: CadCommitUploadRequest,
    current_user: User = Depends(require_permission("cad:upload")),
    db: AsyncSession = Depends(get_db),
) -> CadDocumentOut:
    """
    Commits Cloudinary upload metadata into PostgreSQL, auto-increments revision number
    (Rev 01, Rev 02...), links optional DMP/Requirement records, and invalidates Redis.
    """
    project = await _get_project_with_plant_check(db, project_id, current_user)
    return await CadVaultService.commit_uploaded_document(
        db=db, project=project, payload=payload, actor=current_user
    )


# ---------------------------------------------------------------------------
# 3. Document Listing, Governance, Cross-Linking & Signed Download
# ---------------------------------------------------------------------------


@router.get(
    "/projects/{project_id}/cad/documents",
    response_model=PaginatedCadDocumentsResponse,
)
async def list_project_cad_documents(
    project_id: uuid.UUID,
    category: Optional[str] = Query(default=None, description="PRODUCT | PART"),
    product_id: Optional[uuid.UUID] = Query(default=None),
    part_id: Optional[uuid.UUID] = Query(default=None),
    sub_folder: Optional[str] = Query(default=None),
    cad_format: Optional[str] = Query(default=None),
    status_filter: Optional[str] = Query(default=None, alias="status"),
    latest_only: bool = Query(default=True),
    search: Optional[str] = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    current_user: User = Depends(require_permission("cad:read")),
    db: AsyncSession = Depends(get_db),
) -> PaginatedCadDocumentsResponse:
    """Paginated CAD file browser filtered by Product, Child Part, Category, Format, or Revision."""
    await _get_project_with_plant_check(db, project_id, current_user)
    return await CadVaultService.list_project_documents(
        db=db,
        project_id=project_id,
        category=category,
        product_id=product_id,
        part_id=part_id,
        sub_folder=sub_folder,
        cad_format=cad_format,
        status_filter=status_filter,
        latest_only=latest_only,
        search=search,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/cad/documents/{doc_id}/download-url",
    response_model=CadSignedDownloadResponse,
)
async def get_cad_document_download_url(
    doc_id: uuid.UUID,
    current_user: User = Depends(require_permission("cad:read")),
    db: AsyncSession = Depends(get_db),
) -> CadSignedDownloadResponse:
    """Generates a short-lived download/preview URL after verifying user plant & RBAC."""
    doc = await _get_document_with_plant_check(db, doc_id, current_user)
    return await CadVaultService.generate_signed_download(doc)


@router.patch(
    "/cad/documents/{doc_id}/status",
    response_model=CadDocumentOut,
)
async def update_cad_document_status(
    doc_id: uuid.UUID,
    payload: CadStatusUpdateRequest,
    current_user: User = Depends(require_permission("cad:approve")),
    db: AsyncSession = Depends(get_db),
) -> CadDocumentOut:
    """Transitions CAD revision status (DRAFT | UNDER_REVIEW | RELEASED | OBSOLETE)."""
    doc = await _get_document_with_plant_check(db, doc_id, current_user)
    return await CadVaultService.update_document_status(
        db=db, doc=doc, payload=payload, actor=current_user
    )


@router.patch(
    "/cad/documents/{doc_id}/link",
    response_model=CadDocumentOut,
)
async def update_cad_document_links(
    doc_id: uuid.UUID,
    payload: CadLinkUpdateRequest,
    current_user: User = Depends(require_permission("cad:upload")),
    db: AsyncSession = Depends(get_db),
) -> CadDocumentOut:
    """Wires or updates links between a CAD file and APQP Requirements or DMP Activities."""
    doc = await _get_document_with_plant_check(db, doc_id, current_user)
    return await CadVaultService.update_document_links(
        db=db, doc=doc, payload=payload
    )


@router.delete(
    "/cad/documents/{doc_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_cad_document(
    doc_id: uuid.UUID,
    current_user: User = Depends(require_permission("cad:delete")),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Soft-deletes a CAD revision record and invalidates folder/analytics caches."""
    doc = await _get_document_with_plant_check(db, doc_id, current_user)
    await CadVaultService.soft_delete_document(db=db, doc=doc)


# ---------------------------------------------------------------------------
# 4. Enterprise Storage Analytics (Cloudinary Quota, Plant & Category Breakdown)
# ---------------------------------------------------------------------------


@router.get(
    "/storage/analytics",
    response_model=StorageAnalyticsResponse,
)
async def get_cad_storage_analytics(
    plant_location: Optional[str] = Query(
        default=None, description="Optional plant filter (ALL, BWL, GUJ, SUK)"
    ),
    refresh: bool = Query(default=False, description="Bypass Redis cache"),
    current_user: User = Depends(require_permission("cad:read")),
    db: AsyncSession = Depends(get_db),
) -> StorageAnalyticsResponse:
    """
    Returns aggregated CAD storage usage, plant quota %, Product vs Part split,
    CAD format breakdown (STEP, IGES, DWG, PDF...), and top projects.
    """
    if current_user.role.name != "SUPER_ADMIN" and current_user.plant_location != "ALL":
        effective_scope = current_user.plant_location
    else:
        effective_scope = (
            plant_location.strip().upper()
            if plant_location and plant_location.strip()
            else "ALL"
        )

    return await CadVaultService.get_storage_analytics(
        db=db, plant_scope=effective_scope, bypass_cache=refresh
    )
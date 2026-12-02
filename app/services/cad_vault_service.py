import json
import math
import uuid
from datetime import datetime, timezone
from typing import Dict, List, Optional

import redis.asyncio as aioredis
from fastapi import HTTPException, status
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.models.apqp import DMPActivity, Project
from app.models.requirements import ProjectRequirement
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
    DuplicateCadWarningOut,
    PaginatedCadDocumentsResponse,
    ProjectCadTreeResponse,
    ProjectStorageUsageOut,
    StorageAnalyticsResponse,
    StorageBucketMetric,
)
from app.services.cloudinary_service import CloudinaryService

CAD_TREE_CACHE_TTL = 300
CAD_ANALYTICS_CACHE_TTL = 180


class CadVaultService:
    """
    Enterprise CAD & Engineering Document Vault Engine:
      - Enforces strict Project -> Product -> Part hierarchy
      - Manages automatic CAD revisioning (Rev 01, Rev 02...)
      - Accelerates folder navigation & analytics with Redis caching
    """

    @staticmethod
    def _tree_cache_key(project_id: uuid.UUID) -> str:
        return f"cad:tree:{project_id}"

    @staticmethod
    def _analytics_cache_key(plant_scope: str) -> str:
        return f"cad:analytics:{plant_scope.upper()}"

    @classmethod
    async def invalidate_caches(
        cls, project_id: uuid.UUID, plant_location: str
    ) -> None:
        try:
            r = aioredis.from_url(settings.REDIS_URL, decode_responses=True)
            await r.delete(
                cls._tree_cache_key(project_id),
                cls._analytics_cache_key("ALL"),
                cls._analytics_cache_key(plant_location.upper()),
            )
            await r.aclose()
        except Exception:
            pass

    @staticmethod
    async def _generate_next_doc_code(db: AsyncSession) -> str:
        year = datetime.now(timezone.utc).year
        prefix = f"CAD-{year}-"
        count_stmt = select(func.count(CadDocument.id)).where(
            CadDocument.doc_code.like(f"{prefix}%")
        )
        existing_count = (await db.execute(count_stmt)).scalar_one() or 0
        seq = existing_count + 1
        while True:
            candidate = f"{prefix}{seq:04d}"
            exists = (
                await db.execute(
                    select(CadDocument.id).where(CadDocument.doc_code == candidate)
                )
            ).scalar_one_or_none()
            if not exists:
                return candidate
            seq += 1

    @staticmethod
    async def _generate_next_product_code(
        db: AsyncSession, project_id: uuid.UUID
    ) -> str:
        count_stmt = select(func.count(CadProduct.id)).where(
            CadProduct.project_id == project_id
        )
        existing = (await db.execute(count_stmt)).scalar_one() or 0
        seq = existing + 1
        while True:
            candidate = f"PRD-{seq:03d}"
            exists = (
                await db.execute(
                    select(CadProduct.id).where(
                        CadProduct.project_id == project_id,
                        CadProduct.product_code == candidate,
                    )
                )
            ).scalar_one_or_none()
            if not exists:
                return candidate
            seq += 1

    # -----------------------------------------------------------------------
    # 1. Product & Child Part Folder Management
    # -----------------------------------------------------------------------

    @classmethod
    async def create_product_folder(
        cls,
        db: AsyncSession,
        project: Project,
        payload: CadProductCreateRequest,
        actor: User,
    ) -> CadProduct:
        code = (
            payload.product_code.strip().upper()
            if payload.product_code and payload.product_code.strip()
            else await cls._generate_next_product_code(db, project.id)
        )

        duplicate = (
            await db.execute(
                select(CadProduct.id).where(
                    CadProduct.project_id == project.id,
                    CadProduct.product_code == code,
                )
            )
        ).scalar_one_or_none()
        if duplicate:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Product folder '{code}' already exists in project {project.project_code}.",
            )

        folder_path = CloudinaryService.build_product_folder_path(
            plant_location=project.plant_location,
            project_code=project.project_code,
            product_code=code,
            product_name=payload.product_name,
        )

        product = CadProduct(
            project_id=project.id,
            product_code=code,
            product_name=payload.product_name.strip(),
            umkl_code=payload.umkl_code.strip() if payload.umkl_code else project.umkl_code,
            customer_product_number=(
                payload.customer_product_number.strip()
                if payload.customer_product_number
                else None
            ),
            description=payload.description,
            cloudinary_folder_path=folder_path,
            created_by_id=actor.id,
        )
        db.add(product)
        await db.commit()
        await db.refresh(product)
        await cls.invalidate_caches(project.id, project.plant_location)
        return product

    @classmethod
    async def create_part_folder(
        cls,
        db: AsyncSession,
        project: Project,
        product_id: uuid.UUID,
        payload: CadPartCreateRequest,
        actor: User,
    ) -> CadPart:
        product = (
            await db.execute(
                select(CadProduct).where(
                    CadProduct.id == product_id,
                    CadProduct.project_id == project.id,
                )
            )
        ).scalar_one_or_none()
        if not product:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Parent Product folder not found in this project. A Part must belong to a Product.",
            )

        clean_part_no = payload.part_number.strip().upper()
        duplicate = (
            await db.execute(
                select(CadPart.id).where(
                    CadPart.product_id == product.id,
                    CadPart.part_number == clean_part_no,
                )
            )
        ).scalar_one_or_none()
        if duplicate:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Part '{clean_part_no}' already exists under Product '{product.product_name}'.",
            )

        folder_path = CloudinaryService.build_part_folder_path(
            product_folder_path=product.cloudinary_folder_path,
            part_number=clean_part_no,
            part_name=payload.part_name,
        )

        part = CadPart(
            project_id=project.id,
            product_id=product.id,
            part_number=clean_part_no,
            part_name=payload.part_name.strip(),
            part_type=payload.part_type,
            description=payload.description,
            cloudinary_folder_path=folder_path,
            assigned_engineer_id=payload.assigned_engineer_id or project.responsible_dsn_id,
            created_by_id=actor.id,
        )
        db.add(part)
        await db.commit()
        await db.refresh(part)
        await cls.invalidate_caches(project.id, project.plant_location)
        return part

    # -----------------------------------------------------------------------
    # 2. Folder-Wise Product -> Part Tree (Redis Accelerated)
    # -----------------------------------------------------------------------

    @classmethod
    async def get_project_cad_tree(
        cls,
        db: AsyncSession,
        project: Project,
        bypass_cache: bool = False,
    ) -> ProjectCadTreeResponse:
        cache_key = cls._tree_cache_key(project.id)
        if not bypass_cache:
            try:
                r = aioredis.from_url(settings.REDIS_URL, decode_responses=True)
                cached_raw = await r.get(cache_key)
                await r.aclose()
                if cached_raw:
                    data = json.loads(cached_raw)
                    data["cached"] = True
                    return ProjectCadTreeResponse(**data)
            except Exception:
                pass

        products = (
            (
                await db.execute(
                    select(CadProduct)
                    .options(
                        selectinload(CadProduct.parts).selectinload(
                            CadPart.assigned_engineer
                        )
                    )
                    .where(CadProduct.project_id == project.id)
                    .order_by(CadProduct.product_code.asc())
                )
            )
            .scalars()
            .all()
        )

        # Single aggregated query for document counts & sizes per (product_id, part_id)
        doc_stats_rows = (
            await db.execute(
                select(
                    CadDocument.product_id,
                    CadDocument.part_id,
                    func.count(CadDocument.id).label("doc_count"),
                    func.count(CadDocument.id)
                    .filter(CadDocument.is_latest_revision.is_(True))
                    .label("latest_count"),
                    func.coalesce(func.sum(CadDocument.file_size_bytes), 0).label(
                        "total_bytes"
                    ),
                )
                .where(
                    CadDocument.project_id == project.id,
                    CadDocument.is_deleted.is_(False),
                )
                .group_by(CadDocument.product_id, CadDocument.part_id)
            )
        ).all()

        product_direct_stats: Dict[uuid.UUID, tuple[int, int]] = {}
        part_stats: Dict[uuid.UUID, tuple[int, int, int]] = {}
        for row in doc_stats_rows:
            if row.part_id is None:
                product_direct_stats[row.product_id] = (
                    int(row.doc_count),
                    int(row.total_bytes),
                )
            else:
                part_stats[row.part_id] = (
                    int(row.doc_count),
                    int(row.latest_count),
                    int(row.total_bytes),
                )

        product_nodes: List[CadProductTreeNode] = []
        total_parts = 0
        total_documents = 0
        total_storage_bytes = 0

        for prod in products:
            direct_docs, direct_bytes = product_direct_stats.get(prod.id, (0, 0))
            prod_total_docs = direct_docs
            prod_total_bytes = direct_bytes
            part_nodes: List[CadPartTreeNode] = []

            for part in prod.parts:
                p_docs, p_latest, p_bytes = part_stats.get(part.id, (0, 0, 0))
                prod_total_docs += p_docs
                prod_total_bytes += p_bytes
                part_nodes.append(
                    CadPartTreeNode(
                        id=part.id,
                        product_id=prod.id,
                        part_number=part.part_number,
                        part_name=part.part_name,
                        part_type=part.part_type,
                        cloudinary_folder_path=part.cloudinary_folder_path,
                        assigned_engineer_id=part.assigned_engineer_id,
                        assigned_engineer_name=(
                            part.assigned_engineer.full_name
                            if part.assigned_engineer
                            else None
                        ),
                        document_count=p_docs,
                        latest_revision_count=p_latest,
                        total_size_bytes=p_bytes,
                        created_at=part.created_at,
                    )
                )

            total_parts += len(part_nodes)
            total_documents += prod_total_docs
            total_storage_bytes += prod_total_bytes

            product_nodes.append(
                CadProductTreeNode(
                    id=prod.id,
                    project_id=project.id,
                    product_code=prod.product_code,
                    product_name=prod.product_name,
                    umkl_code=prod.umkl_code,
                    customer_product_number=prod.customer_product_number,
                    cloudinary_folder_path=prod.cloudinary_folder_path,
                    product_level_doc_count=direct_docs,
                    total_doc_count=prod_total_docs,
                    total_size_bytes=prod_total_bytes,
                    parts=part_nodes,
                    created_at=prod.created_at,
                )
            )

        root_path = (
            f"{settings.CLOUDINARY_BASE_FOLDER.strip('/')}/"
            f"{CloudinaryService.slugify(project.plant_location.upper(), 'BWL')}/"
            f"{CloudinaryService.slugify(project.project_code.upper(), 'PRJ')}"
        )

        response = ProjectCadTreeResponse(
            project_id=project.id,
            project_code=project.project_code,
            plant_location=project.plant_location,
            customer_name=project.customer_name,
            model_name=project.model_name,
            root_cloudinary_path=root_path,
            total_products=len(product_nodes),
            total_parts=total_parts,
            total_documents=total_documents,
            total_storage_bytes=total_storage_bytes,
            cached=False,
            products=product_nodes,
        )

        try:
            r = aioredis.from_url(settings.REDIS_URL, decode_responses=True)
            await r.setex(cache_key, CAD_TREE_CACHE_TTL, response.model_dump_json())
            await r.aclose()
        except Exception:
            pass

        return response

    # -----------------------------------------------------------------------
    # 3. Direct Cloudinary Upload Signing & Metadata Commit
    # -----------------------------------------------------------------------

    @classmethod
    async def prepare_signed_upload(
        cls,
        db: AsyncSession,
        project: Project,
        payload: CadSignUploadRequest,
    ) -> CadSignUploadResponse:
        normalized_stem, _, resource_type = CloudinaryService.parse_and_validate_filename(
            payload.file_name, payload.file_size_bytes
        )

        product = (
            await db.execute(
                select(CadProduct).where(
                    CadProduct.id == payload.product_id,
                    CadProduct.project_id == project.id,
                )
            )
        ).scalar_one_or_none()
        if not product:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Target Product folder does not exist in this project.",
            )

        if payload.category == "PRODUCT":
            sub_folder = (
                "product_cad"
                if payload.sub_folder not in {"product_cad", "2d_drawings", "validation_reports"}
                else payload.sub_folder
            )
            target_folder = f"{product.cloudinary_folder_path}/{sub_folder}"
        else:
            part = (
                await db.execute(
                    select(CadPart).where(
                        CadPart.id == payload.part_id,
                        CadPart.product_id == product.id,
                        CadPart.project_id == project.id,
                    )
                )
            ).scalar_one_or_none()
            if not part:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Target Part folder does not belong to the selected Product.",
                )
            target_folder = f"{part.cloudinary_folder_path}/{payload.sub_folder}"

        # Compute next revision number for this exact (product, part, sub_folder, normalized_stem)
        max_rev_stmt = select(func.coalesce(func.max(CadDocument.revision_number), 0)).where(
            CadDocument.project_id == project.id,
            CadDocument.product_id == product.id,
            CadDocument.part_id == payload.part_id,
            CadDocument.sub_folder == payload.sub_folder,
            CadDocument.base_name == normalized_stem,
            CadDocument.is_deleted.is_(False),
        )
        current_max_rev = (await db.execute(max_rev_stmt)).scalar_one() or 0
        next_rev = int(current_max_rev) + 1
        next_rev_label = f"Rev {next_rev:02d}"

        # Optional SHA-256 binary duplicate check
        duplicate_warning: Optional[DuplicateCadWarningOut] = None
        if payload.sha256_checksum:
            dup_doc = (
                await db.execute(
                    select(CadDocument)
                    .where(
                        CadDocument.project_id == project.id,
                        CadDocument.product_id == product.id,
                        CadDocument.part_id == payload.part_id,
                        CadDocument.sha256_checksum == payload.sha256_checksum.lower(),
                        CadDocument.is_deleted.is_(False),
                    )
                    .order_by(CadDocument.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if dup_doc:
                duplicate_warning = DuplicateCadWarningOut(
                    doc_id=dup_doc.id,
                    doc_code=dup_doc.doc_code,
                    file_name=dup_doc.file_name,
                    revision_label=dup_doc.revision_label,
                    uploaded_at=dup_doc.created_at,
                )

        signed = CloudinaryService.create_signed_upload_payload(
            target_folder=target_folder,
            file_name=payload.file_name,
            revision_label=next_rev_label,
            resource_type=resource_type,
        )

        return CadSignUploadResponse(
            **signed,
            next_revision_number=next_rev,
            next_revision_label=next_rev_label,
            duplicate_match=duplicate_warning,
        )

    @classmethod
    async def commit_uploaded_document(
        cls,
        db: AsyncSession,
        project: Project,
        payload: CadCommitUploadRequest,
        actor: User,
    ) -> CadDocumentOut:
        normalized_stem, cad_format, default_res_type = (
            CloudinaryService.parse_and_validate_filename(
                payload.file_name, payload.file_size_bytes
            )
        )

        CloudinaryService.verify_cloudinary_callback(
            public_id=payload.cloudinary_public_id,
            version=payload.cloudinary_version,
            signature=payload.cloudinary_signature,
        )

        product = (
            await db.execute(
                select(CadProduct).where(
                    CadProduct.id == payload.product_id,
                    CadProduct.project_id == project.id,
                )
            )
        ).scalar_one_or_none()
        if not product:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Product folder not found.",
            )

        part: Optional[CadPart] = None
        if payload.category == "PART":
            part = (
                await db.execute(
                    select(CadPart).where(
                        CadPart.id == payload.part_id,
                        CadPart.product_id == product.id,
                        CadPart.project_id == project.id,
                    )
                )
            ).scalar_one_or_none()
            if not part:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Part folder not found under the specified Product.",
                )

        # Determine revision number and demote prior revisions of the same CAD stem
        max_rev_stmt = select(func.coalesce(func.max(CadDocument.revision_number), 0)).where(
            CadDocument.project_id == project.id,
            CadDocument.product_id == product.id,
            CadDocument.part_id == payload.part_id,
            CadDocument.sub_folder == payload.sub_folder,
            CadDocument.base_name == normalized_stem,
            CadDocument.is_deleted.is_(False),
        )
        next_rev = int((await db.execute(max_rev_stmt)).scalar_one() or 0) + 1
        next_rev_label = f"Rev {next_rev:02d}"

        if next_rev > 1:
            await db.execute(
                update(CadDocument)
                .where(
                    CadDocument.project_id == project.id,
                    CadDocument.product_id == product.id,
                    CadDocument.part_id == payload.part_id,
                    CadDocument.sub_folder == payload.sub_folder,
                    CadDocument.base_name == normalized_stem,
                    CadDocument.is_latest_revision.is_(True),
                )
                .values(is_latest_revision=False)
            )

        doc_code = await cls._generate_next_doc_code(db)
        doc = CadDocument(
            project_id=project.id,
            category=payload.category,
            product_id=product.id,
            part_id=part.id if part else None,
            sub_folder=payload.sub_folder,
            doc_code=doc_code,
            file_name=payload.file_name.strip(),
            base_name=normalized_stem,
            cad_format=cad_format,
            revision_number=next_rev,
            revision_label=next_rev_label,
            is_latest_revision=True,
            status="DRAFT",
            gate_number=payload.gate_number,
            file_size_bytes=payload.file_size_bytes,
            sha256_checksum=payload.sha256_checksum.lower() if payload.sha256_checksum else None,
            cloudinary_public_id=payload.cloudinary_public_id,
            cloudinary_resource_type=payload.cloudinary_resource_type or default_res_type,
            cloudinary_secure_url=payload.cloudinary_secure_url,
            cloudinary_version=payload.cloudinary_version,
            uploaded_by_id=actor.id,
            linked_requirement_id=payload.linked_requirement_id,
            linked_dmp_activity_id=payload.linked_dmp_activity_id,
            remarks=payload.remarks,
        )
        db.add(doc)

        # Auto-wire document URL onto linked DMPActivity if provided
        if payload.linked_dmp_activity_id:
            dmp_act = (
                await db.execute(
                    select(DMPActivity).where(
                        DMPActivity.id == payload.linked_dmp_activity_id,
                        DMPActivity.project_id == project.id,
                    )
                )
            ).scalar_one_or_none()
            if dmp_act:
                dmp_act.document_url = payload.cloudinary_secure_url

        await db.commit()
        await cls.invalidate_caches(project.id, project.plant_location)

        hydrated = (
            await db.execute(
                select(CadDocument)
                .options(
                    selectinload(CadDocument.product),
                    selectinload(CadDocument.part),
                    selectinload(CadDocument.uploaded_by),
                    selectinload(CadDocument.approved_by),
                )
                .where(CadDocument.id == doc.id)
            )
        ).scalar_one()

        return cls.serialize_document(hydrated)

    @staticmethod
    def serialize_document(doc: CadDocument) -> CadDocumentOut:
        return CadDocumentOut(
            id=doc.id,
            project_id=doc.project_id,
            category=doc.category,
            product_id=doc.product_id,
            product_code=doc.product.product_code,
            product_name=doc.product.product_name,
            part_id=doc.part_id,
            part_number=doc.part.part_number if doc.part else None,
            part_name=doc.part.part_name if doc.part else None,
            sub_folder=doc.sub_folder,
            doc_code=doc.doc_code,
            file_name=doc.file_name,
            cad_format=doc.cad_format,
            revision_number=doc.revision_number,
            revision_label=doc.revision_label,
            is_latest_revision=doc.is_latest_revision,
            status=doc.status,
            gate_number=doc.gate_number,
            file_size_bytes=doc.file_size_bytes,
            sha256_checksum=doc.sha256_checksum,
            cloudinary_public_id=doc.cloudinary_public_id,
            cloudinary_resource_type=doc.cloudinary_resource_type,
            uploaded_by_id=doc.uploaded_by_id,
            uploaded_by_name=doc.uploaded_by.full_name,
            approved_by_id=doc.approved_by_id,
            approved_by_name=doc.approved_by.full_name if doc.approved_by else None,
            approved_at=doc.approved_at,
            linked_requirement_id=doc.linked_requirement_id,
            linked_dmp_activity_id=doc.linked_dmp_activity_id,
            remarks=doc.remarks,
            created_at=doc.created_at,
            updated_at=doc.updated_at,
        )

    # -----------------------------------------------------------------------
    # 4. Paginated Listing, Governance & Signed Downloads
    # -----------------------------------------------------------------------

    @classmethod
    async def list_project_documents(
        cls,
        db: AsyncSession,
        project_id: uuid.UUID,
        category: Optional[str] = None,
        product_id: Optional[uuid.UUID] = None,
        part_id: Optional[uuid.UUID] = None,
        sub_folder: Optional[str] = None,
        cad_format: Optional[str] = None,
        status_filter: Optional[str] = None,
        latest_only: bool = True,
        search: Optional[str] = None,
        page: int = 1,
        page_size: int = 25,
    ) -> PaginatedCadDocumentsResponse:
        filters = [
            CadDocument.project_id == project_id,
            CadDocument.is_deleted.is_(False),
        ]
        if category:
            filters.append(CadDocument.category == category.upper())
        if product_id:
            filters.append(CadDocument.product_id == product_id)
        if part_id:
            filters.append(CadDocument.part_id == part_id)
        if sub_folder:
            filters.append(CadDocument.sub_folder == sub_folder)
        if cad_format:
            filters.append(CadDocument.cad_format == cad_format.upper())
        if status_filter:
            filters.append(CadDocument.status == status_filter.upper())
        if latest_only:
            filters.append(CadDocument.is_latest_revision.is_(True))
        if search and search.strip():
            term = f"%{search.strip()}%"
            filters.append(
                CadDocument.file_name.ilike(term) | CadDocument.doc_code.ilike(term)
            )

        total = (
            await db.execute(select(func.count(CadDocument.id)).where(*filters))
        ).scalar_one() or 0

        stmt = (
            select(CadDocument)
            .options(
                selectinload(CadDocument.product),
                selectinload(CadDocument.part),
                selectinload(CadDocument.uploaded_by),
                selectinload(CadDocument.approved_by),
            )
            .where(*filters)
            .order_by(CadDocument.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        docs = (await db.execute(stmt)).scalars().all()
        total_pages = max(1, math.ceil(total / page_size))

        return PaginatedCadDocumentsResponse(
            items=[cls.serialize_document(d) for d in docs],
            total=int(total),
            page=page,
            page_size=page_size,
            total_pages=total_pages,
        )

    @classmethod
    async def update_document_status(
        cls,
        db: AsyncSession,
        doc: CadDocument,
        payload: CadStatusUpdateRequest,
        actor: User,
    ) -> CadDocumentOut:
        doc.status = payload.status
        if payload.remarks is not None:
            doc.remarks = payload.remarks
        if payload.status == "RELEASED":
            doc.approved_by_id = actor.id
            doc.approved_at = datetime.now(timezone.utc)

        await db.commit()
        await cls.invalidate_caches(doc.project_id, doc.project.plant_location)
        return cls.serialize_document(doc)

    @classmethod
    async def update_document_links(
        cls,
        db: AsyncSession,
        doc: CadDocument,
        payload: CadLinkUpdateRequest,
    ) -> CadDocumentOut:
        doc.linked_requirement_id = payload.linked_requirement_id
        doc.linked_dmp_activity_id = payload.linked_dmp_activity_id
        if payload.remarks is not None:
            doc.remarks = payload.remarks

        if payload.linked_dmp_activity_id:
            dmp_act = (
                await db.execute(
                    select(DMPActivity).where(
                        DMPActivity.id == payload.linked_dmp_activity_id,
                        DMPActivity.project_id == doc.project_id,
                    )
                )
            ).scalar_one_or_none()
            if dmp_act:
                dmp_act.document_url = doc.cloudinary_secure_url

        await db.commit()
        return cls.serialize_document(doc)

    @classmethod
    async def generate_signed_download(
        cls,
        doc: CadDocument,
    ) -> CadSignedDownloadResponse:
        download_url, ttl = CloudinaryService.build_download_url(
            secure_url=doc.cloudinary_secure_url,
            file_name=doc.file_name,
            resource_type=doc.cloudinary_resource_type,
        )
        return CadSignedDownloadResponse(
            doc_id=doc.id,
            doc_code=doc.doc_code,
            file_name=doc.file_name,
            cad_format=doc.cad_format,
            revision_label=doc.revision_label,
            download_url=download_url,
            expires_in_seconds=ttl,
        )

    @classmethod
    async def soft_delete_document(
        cls,
        db: AsyncSession,
        doc: CadDocument,
    ) -> None:
        doc.is_deleted = True
        doc.is_latest_revision = False
        await db.commit()
        await cls.invalidate_caches(doc.project_id, doc.project.plant_location)

    # -----------------------------------------------------------------------
    # 5. Enterprise Storage Analytics Engine
    # -----------------------------------------------------------------------

    @classmethod
    async def get_storage_analytics(
        cls,
        db: AsyncSession,
        plant_scope: str = "ALL",
        bypass_cache: bool = False,
    ) -> StorageAnalyticsResponse:
        normalized_scope = plant_scope.strip().upper()
        cache_key = cls._analytics_cache_key(normalized_scope)

        if not bypass_cache:
            try:
                r = aioredis.from_url(settings.REDIS_URL, decode_responses=True)
                cached_raw = await r.get(cache_key)
                await r.aclose()
                if cached_raw:
                    return StorageAnalyticsResponse(**json.loads(cached_raw))
            except Exception:
                pass

        base_filters = [CadDocument.is_deleted.is_(False)]
        if normalized_scope != "ALL":
            base_filters.append(Project.plant_location == normalized_scope)

        # Totals summary
        totals_row = (
            await db.execute(
                select(
                    func.count(CadDocument.id).label("total_files"),
                    func.count(CadDocument.id)
                    .filter(CadDocument.is_latest_revision.is_(True))
                    .label("latest_files"),
                    func.count(CadDocument.id)
                    .filter(CadDocument.is_latest_revision.is_(False))
                    .label("archived_files"),
                    func.coalesce(func.sum(CadDocument.file_size_bytes), 0).label(
                        "total_bytes"
                    ),
                )
                .select_from(CadDocument)
                .join(Project, Project.id == CadDocument.project_id)
                .where(*base_filters)
            )
        ).one()

        total_files = int(totals_row.total_files or 0)
        latest_files = int(totals_row.latest_files or 0)
        archived_files = int(totals_row.archived_files or 0)
        total_bytes = int(totals_row.total_bytes or 0)

        total_mb = round(total_bytes / (1024 * 1024), 2)
        total_gb = round(total_bytes / (1024 * 1024 * 1024), 4)
        quota_gb = (
            settings.PLANT_STORAGE_QUOTA_GB * 3
            if normalized_scope == "ALL"
            else settings.PLANT_STORAGE_QUOTA_GB
        )
        quota_pct = round(min(100.0, (total_gb / quota_gb) * 100.0), 2) if quota_gb > 0 else 0.0

        def _to_buckets(rows, label_map: Optional[Dict[str, str]] = None) -> List[StorageBucketMetric]:
            buckets: List[StorageBucketMetric] = []
            for row in rows:
                b_bytes = int(row.total_bytes or 0)
                key_val = str(row.bucket_key)
                buckets.append(
                    StorageBucketMetric(
                        key=key_val,
                        label=label_map.get(key_val, key_val) if label_map else key_val,
                        file_count=int(row.file_count or 0),
                        total_bytes=b_bytes,
                        total_mb=round(b_bytes / (1024 * 1024), 2),
                        percentage_of_used=(
                            round((b_bytes / total_bytes) * 100.0, 2)
                            if total_bytes > 0
                            else 0.0
                        ),
                    )
                )
            return buckets

        # Breakdown by Category (PRODUCT vs PART)
        cat_rows = (
            await db.execute(
                select(
                    CadDocument.category.label("bucket_key"),
                    func.count(CadDocument.id).label("file_count"),
                    func.coalesce(func.sum(CadDocument.file_size_bytes), 0).label("total_bytes"),
                )
                .select_from(CadDocument)
                .join(Project, Project.id == CadDocument.project_id)
                .where(*base_filters)
                .group_by(CadDocument.category)
                .order_by(func.sum(CadDocument.file_size_bytes).desc())
            )
        ).all()

        # Breakdown by CAD Format
        fmt_rows = (
            await db.execute(
                select(
                    CadDocument.cad_format.label("bucket_key"),
                    func.count(CadDocument.id).label("file_count"),
                    func.coalesce(func.sum(CadDocument.file_size_bytes), 0).label("total_bytes"),
                )
                .select_from(CadDocument)
                .join(Project, Project.id == CadDocument.project_id)
                .where(*base_filters)
                .group_by(CadDocument.cad_format)
                .order_by(func.sum(CadDocument.file_size_bytes).desc())
            )
        ).all()

        # Breakdown by Plant
        plant_rows = (
            await db.execute(
                select(
                    Project.plant_location.label("bucket_key"),
                    func.count(CadDocument.id).label("file_count"),
                    func.coalesce(func.sum(CadDocument.file_size_bytes), 0).label("total_bytes"),
                )
                .select_from(CadDocument)
                .join(Project, Project.id == CadDocument.project_id)
                .where(*base_filters)
                .group_by(Project.plant_location)
                .order_by(func.sum(CadDocument.file_size_bytes).desc())
            )
        ).all()

        # Breakdown by Governance Status
        status_rows = (
            await db.execute(
                select(
                    CadDocument.status.label("bucket_key"),
                    func.count(CadDocument.id).label("file_count"),
                    func.coalesce(func.sum(CadDocument.file_size_bytes), 0).label("total_bytes"),
                )
                .select_from(CadDocument)
                .join(Project, Project.id == CadDocument.project_id)
                .where(*base_filters)
                .group_by(CadDocument.status)
                .order_by(func.sum(CadDocument.file_size_bytes).desc())
            )
        ).all()

        # Top 10 Storage-Consuming Projects
        top_proj_rows = (
            await db.execute(
                select(
                    Project.id,
                    Project.project_code,
                    Project.customer_name,
                    Project.model_name,
                    Project.plant_location,
                    func.count(func.distinct(CadProduct.id)).label("product_count"),
                    func.count(func.distinct(CadPart.id)).label("part_count"),
                    func.count(CadDocument.id).label("file_count"),
                    func.coalesce(func.sum(CadDocument.file_size_bytes), 0).label("total_bytes"),
                )
                .select_from(Project)
                .outerjoin(CadProduct, CadProduct.project_id == Project.id)
                .outerjoin(CadPart, CadPart.project_id == Project.id)
                .outerjoin(
                    CadDocument,
                    (CadDocument.project_id == Project.id) & (CadDocument.is_deleted.is_(False)),
                )
                .where(
                    *(
                        [Project.plant_location == normalized_scope]
                        if normalized_scope != "ALL"
                        else []
                    )
                )
                .group_by(Project.id)
                .order_by(func.coalesce(func.sum(CadDocument.file_size_bytes), 0).desc())
                .limit(10)
            )
        ).all()

        top_projects = [
            ProjectStorageUsageOut(
                project_id=r.id,
                project_code=r.project_code,
                customer_name=r.customer_name,
                model_name=r.model_name,
                plant_location=r.plant_location,
                product_count=int(r.product_count or 0),
                part_count=int(r.part_count or 0),
                file_count=int(r.file_count or 0),
                total_bytes=int(r.total_bytes or 0),
                total_mb=round(int(r.total_bytes or 0) / (1024 * 1024), 2),
            )
            for r in top_proj_rows
        ]

        analytics = StorageAnalyticsResponse(
            plant_scope=normalized_scope,
            total_files=total_files,
            latest_revision_files=latest_files,
            archived_revision_files=archived_files,
            total_used_bytes=total_bytes,
            total_used_mb=total_mb,
            total_used_gb=total_gb,
            quota_gb=quota_gb,
            quota_used_percentage=quota_pct,
            by_category=_to_buckets(
                cat_rows,
                {
                    "PRODUCT": "Product Assembly CADs",
                    "PART": "Child Part CADs",
                },
            ),
            by_format=_to_buckets(fmt_rows),
            by_plant=_to_buckets(plant_rows),
            by_status=_to_buckets(status_rows),
            top_projects=top_projects,
        )

        try:
            r = aioredis.from_url(settings.REDIS_URL, decode_responses=True)
            await r.setex(cache_key, CAD_ANALYTICS_CACHE_TTL, analytics.model_dump_json())
            await r.aclose()
        except Exception:
            pass

        return analytics
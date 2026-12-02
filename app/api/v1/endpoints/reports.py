import io
import uuid
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import require_permission, verify_plant_access
from app.core.database import get_db
from app.core.rate_limiter import api_rate_limiter
from app.models.apqp import Project, ProjectChecklist
from app.models.identity import User
from app.services.excel_export_service import ExcelExportService
from app.services.pdf_report_service import PDFReportService

router = APIRouter(
    prefix="/reports",
    tags=["Excel & PDF Reports"],
    dependencies=[Depends(api_rate_limiter)],
)

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PDF_MEDIA_TYPE = "application/pdf"


def _build_download_response(
    buffer: io.BytesIO, filename: str, media_type: str
) -> StreamingResponse:
    return StreamingResponse(
        buffer,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Access-Control-Expose-Headers": "Content-Disposition",
        },
    )


@router.get("/projects/{project_id}/dmp.xlsx")
async def download_project_dmp_excel(
    project_id: uuid.UUID,
    current_user: User = Depends(require_permission("project:read")),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    """Downloads the formatted Uno Minda Design Micro Plan (DMP) .xlsx workbook."""
    project = (
        await db.execute(select(Project).where(Project.id == project_id))
    ).scalar_one_or_none()
    if not project:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Project not found."
        )
    verify_plant_access(current_user, project.plant_location)

    stream, filename = await ExcelExportService.export_project_dmp_xlsx(db, project.id)
    return _build_download_response(stream, filename, XLSX_MEDIA_TYPE)


@router.get("/master-matrix.xlsx")
async def download_master_matrix_excel(
    plant_location: Optional[str] = Query(
        default=None,
        description="Optional plant filter (e.g., BWL, GUJ, SUK). Defaults to user's assigned plant or ALL.",
    ),
    current_user: User = Depends(require_permission("dashboard:view")),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    """Downloads the Uno Minda Master Matrix Dashboard .xlsx workbook with RAG cells & Grade badges."""
    if plant_location and plant_location.strip():
        target_scope = plant_location.strip().upper()
        if target_scope != "ALL":
            verify_plant_access(current_user, target_scope)
        elif current_user.role.name != "SUPER_ADMIN" and current_user.plant_location != "ALL":
            target_scope = current_user.plant_location
    else:
        target_scope = (
            "ALL"
            if current_user.role.name == "SUPER_ADMIN"
            else current_user.plant_location
        )

    stream, filename = await ExcelExportService.export_master_matrix_xlsx(
        db=db, plant_scope=target_scope
    )
    return _build_download_response(stream, filename, XLSX_MEDIA_TYPE)


@router.get("/checklists/{checklist_id}.xlsx")
async def download_checklist_excel(
    checklist_id: uuid.UUID,
    current_user: User = Depends(require_permission("project:read")),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    """Downloads a Quality Checksheet .xlsx workbook (Checksheet + Linked Observation Tickets)."""
    stmt = (
        select(ProjectChecklist)
        .options(selectinload(ProjectChecklist.project))
        .where(ProjectChecklist.id == checklist_id)
    )
    checklist = (await db.execute(stmt)).scalar_one_or_none()
    if not checklist:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Checksheet not found."
        )
    verify_plant_access(current_user, checklist.project.plant_location)

    stream, filename = await ExcelExportService.export_checklist_xlsx(db, checklist.id)
    return _build_download_response(stream, filename, XLSX_MEDIA_TYPE)


@router.get("/projects/{project_id}/gates/{gate_number}/certificate.pdf")
async def download_gate_certificate_pdf(
    project_id: uuid.UUID,
    gate_number: int = Path(..., ge=1, le=4),
    current_user: User = Depends(require_permission("project:read")),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    """
    Downloads the official PDF Gate Sign-Off & Compliance Certificate for Gate 1..4.
    Includes a DRAFT watermark if the Gate has not yet received both Admin signatures.
    """
    project = (
        await db.execute(select(Project).where(Project.id == project_id))
    ).scalar_one_or_none()
    if not project:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Project not found."
        )
    verify_plant_access(current_user, project.plant_location)

    stream, filename = await PDFReportService.generate_gate_certificate_pdf(
        db=db, project_id=project.id, gate_number=gate_number
    )
    return _build_download_response(stream, filename, PDF_MEDIA_TYPE)
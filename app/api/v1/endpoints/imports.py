import uuid
from typing import Literal, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_permission, verify_plant_access
from app.core.database import get_db
from app.core.rate_limiter import api_rate_limiter
from app.models.identity import User
from app.schemas.import_export import DMPExcelImportResponse
from app.services.excel_import_service import ExcelImportService

router = APIRouter(
    prefix="/imports",
    tags=["Legacy Excel Migration"],
    dependencies=[Depends(api_rate_limiter)],
)

MAX_XLSX_SIZE_BYTES = 10 * 1024 * 1024  # 10 MB


@router.post("/dmp-excel", response_model=DMPExcelImportResponse)
async def import_legacy_dmp_workbook(
    file: UploadFile = File(..., description="Uno Minda Design Micro Plan (.xlsx) workbook"),
    customer_name: str = Form(..., min_length=2, max_length=100, examples=["MSIL"]),
    model_name: str = Form(..., min_length=1, max_length=100, examples=["Y43"]),
    responsible_dsn_id: uuid.UUID = Form(..., description="Primary Design Engineer UUID"),
    plant_location: str = Form(default="BWL", min_length=2, max_length=50),
    development_type: Literal["FMS", "BTP"] = Form(default="BTP"),
    category: Literal["A1", "G3", "AS"] = Form(default="A1"),
    project_code: Optional[str] = Form(default=None, max_length=50),
    umkl_code: Optional[str] = Form(default=None, max_length=100),
    team_id: Optional[uuid.UUID] = Form(default=None),
    dry_run: bool = Form(
        default=True,
        description="True to preview parsed activities/milestones without saving; False to create project",
    ),
    current_user: User = Depends(require_permission("project:create")),
    db: AsyncSession = Depends(get_db),
) -> DMPExcelImportResponse:
    """
    Parses a legacy Uno Minda Design Micro Plan (.xlsx) file and either returns a
    structured JSON preview (dry_run=true) or creates a full APQP Project (dry_run=false).
    """
    if not file.filename or not file.filename.lower().endswith(".xlsx"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only .xlsx Excel workbooks are supported.",
        )

    verify_plant_access(current_user, plant_location.strip().upper())

    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded Excel file is empty.",
        )
    if len(raw_bytes) > MAX_XLSX_SIZE_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="Excel file exceeds the 10 MB maximum upload limit.",
        )

    return await ExcelImportService.import_legacy_dmp_xlsx(
        db=db,
        file_bytes=raw_bytes,
        customer_name=customer_name,
        model_name=model_name,
        responsible_dsn_id=responsible_dsn_id,
        created_by_id=current_user.id,
        plant_location=plant_location,
        development_type=development_type,
        category=category,
        project_code=project_code,
        umkl_code=umkl_code,
        team_id=team_id,
        dry_run=dry_run,
    )
import uuid
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import get_current_active_user, require_permission, verify_plant_access
from app.core.database import get_db
from app.core.rate_limiter import api_rate_limiter
from app.models.employee import (
    EmployeeDocument,
    LeaveRequest,
    PerformanceReview,
    WorkShift,
)
from app.models.identity import User
from app.schemas.employee import (
    EmployeeDocumentCreate,
    EmployeeDocumentOut,
    EmployeeProfilePatchRequest,
    EmployeeWorkspaceResponse,
    LeaveDecisionRequest,
    LeaveRequestCreate,
    LeaveRequestOut,
    PaginatedEmployeesResponse,
    PerformanceReviewCreate,
    PerformanceReviewOut,
    SelfAssessmentSubmitRequest,
    ManagerReviewSubmitRequest,
    WorkShiftCreateRequest,
    WorkShiftOut,
)
from app.services.employee_service import EmployeeWorkspaceService

router = APIRouter(
    prefix="/employees",
    tags=["Employee Management"],
    dependencies=[Depends(api_rate_limiter)],
)


@router.get("", response_model=PaginatedEmployeesResponse)
async def list_employees_directory(
    search: Optional[str] = Query(default=None),
    department: Optional[str] = Query(default=None),
    plant_location: Optional[str] = Query(default=None),
    is_active: Optional[bool] = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=8, ge=1, le=100),
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> PaginatedEmployeesResponse:
    """Powers Left-Pane Employee Master List (1-8 of 142) & Employee Directory."""
    plant_scope = (
        "ALL"
        if current_user.role.name == "SUPER_ADMIN" or current_user.plant_location == "ALL"
        else current_user.plant_location
    )
    return await EmployeeWorkspaceService.list_employees(
        db=db,
        plant_scope=plant_scope,
        search=search,
        department=department,
        plant_filter=plant_location,
        is_active=is_active,
        page=page,
        page_size=page_size,
    )


@router.get("/shifts", response_model=List[WorkShiftOut])
async def list_work_shifts(
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> List[WorkShiftOut]:
    rows = (
        (
            await db.execute(
                select(WorkShift)
                .where(WorkShift.is_active.is_(True))
                .order_by(WorkShift.name.asc())
            )
        )
        .scalars()
        .all()
    )
    return [WorkShiftOut.model_validate(s) for s in rows]


@router.post(
    "/shifts",
    response_model=WorkShiftOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_work_shift(
    payload: WorkShiftCreateRequest,
    current_user: User = Depends(require_permission("users:manage")),
    db: AsyncSession = Depends(get_db),
) -> WorkShiftOut:
    shift = WorkShift(**payload.model_dump())
    db.add(shift)
    await db.commit()
    await db.refresh(shift)
    return WorkShiftOut.model_validate(shift)


@router.get("/{user_id}/workspace", response_model=EmployeeWorkspaceResponse)
async def get_employee_workspace(
    user_id: uuid.UUID,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> EmployeeWorkspaceResponse:
    """Powers the Right-Pane Hero Profile Card, Workload Donut, Project Allocations & Activity Charts."""
    ws = await EmployeeWorkspaceService.get_employee_workspace(db, user_id)
    verify_plant_access(current_user, ws.plant_location)
    return ws


@router.patch("/{user_id}/profile", response_model=EmployeeWorkspaceResponse)
async def update_employee_hr_profile(
    user_id: uuid.UUID,
    payload: EmployeeProfilePatchRequest,
    current_user: User = Depends(require_permission("users:manage")),
    db: AsyncSession = Depends(get_db),
) -> EmployeeWorkspaceResponse:
    """Updates designation, phone, joining date, employment type, location, shift, and reporting manager."""
    return await EmployeeWorkspaceService.update_employee_profile(
        db=db, user_id=user_id, payload=payload, actor=current_user
    )


# ---------------------------------------------------------------------------
# Leave Management (Self-Service + Manager/HR Approvals)
# ---------------------------------------------------------------------------


@router.get("/leaves", response_model=List[LeaveRequestOut])
async def list_leave_requests(
    user_id: Optional[uuid.UUID] = Query(default=None),
    status_filter: Optional[str] = Query(default=None, alias="status"),
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> List[LeaveRequestOut]:
    is_manager_or_admin = current_user.role.name in (
        "SUPER_ADMIN",
        "ADMIN_1",
        "ADMIN_2",
    )
    stmt = (
        select(LeaveRequest)
        .options(
            selectinload(LeaveRequest.employee),
            selectinload(LeaveRequest.approved_by),
        )
        .order_by(LeaveRequest.created_at.desc())
    )
    if user_id:
        stmt = stmt.where(LeaveRequest.user_id == user_id)
    elif not is_manager_or_admin:
        stmt = stmt.where(LeaveRequest.user_id == current_user.id)

    if status_filter:
        stmt = stmt.where(LeaveRequest.status == status_filter.upper())

    rows = (await db.execute(stmt)).scalars().all()
    return [
        LeaveRequestOut(
            id=r.id,
            user_id=r.user_id,
            employee_name=r.employee.full_name,
            employee_code=r.employee.employee_id,
            leave_type=r.leave_type,
            start_date=r.start_date,
            end_date=r.end_date,
            days_count=r.days_count,
            reason=r.reason,
            status=r.status,
            approved_by_name=r.approved_by.full_name if r.approved_by else None,
            reviewer_remarks=r.reviewer_remarks,
            decided_at=r.decided_at,
            created_at=r.created_at,
        )
        for r in rows
    ]


@router.post(
    "/leaves",
    response_model=LeaveRequestOut,
    status_code=status.HTTP_201_CREATED,
)
async def apply_for_leave(
    payload: LeaveRequestCreate,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> LeaveRequestOut:
    if payload.end_date < payload.start_date:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="End date cannot be earlier than start date.",
        )
    leave = LeaveRequest(
        user_id=current_user.id,
        leave_type=payload.leave_type,
        start_date=payload.start_date,
        end_date=payload.end_date,
        days_count=payload.days_count,
        reason=payload.reason.strip(),
        status="PENDING",
    )
    db.add(leave)
    await db.commit()
    await db.refresh(leave)
    return LeaveRequestOut(
        id=leave.id,
        user_id=current_user.id,
        employee_name=current_user.full_name,
        employee_code=current_user.employee_id,
        leave_type=leave.leave_type,
        start_date=leave.start_date,
        end_date=leave.end_date,
        days_count=leave.days_count,
        reason=leave.reason,
        status=leave.status,
        created_at=leave.created_at,
    )


@router.patch("/leaves/{leave_id}/decide", response_model=LeaveRequestOut)
async def decide_leave_request(
    leave_id: uuid.UUID,
    payload: LeaveDecisionRequest,
    current_user: User = Depends(require_permission("users:manage")),
    db: AsyncSession = Depends(get_db),
) -> LeaveRequestOut:
    leave = (
        await db.execute(
            select(LeaveRequest)
            .options(selectinload(LeaveRequest.employee))
            .where(LeaveRequest.id == leave_id)
        )
    ).scalar_one_or_none()
    if not leave:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Leave request not found."
        )

    leave.status = payload.decision
    leave.approved_by_id = current_user.id
    leave.reviewer_remarks = payload.reviewer_remarks
    leave.decided_at = datetime.now(timezone.utc)
    await db.commit()

    return LeaveRequestOut(
        id=leave.id,
        user_id=leave.user_id,
        employee_name=leave.employee.full_name,
        employee_code=leave.employee.employee_id,
        leave_type=leave.leave_type,
        start_date=leave.start_date,
        end_date=leave.end_date,
        days_count=leave.days_count,
        reason=leave.reason,
        status=leave.status,
        approved_by_name=current_user.full_name,
        reviewer_remarks=leave.reviewer_remarks,
        decided_at=leave.decided_at,
        created_at=leave.created_at,
    )


# ---------------------------------------------------------------------------
# Employee Documents & Performance Reviews
# ---------------------------------------------------------------------------


@router.get("/{user_id}/documents", response_model=List[EmployeeDocumentOut])
async def list_employee_documents(
    user_id: uuid.UUID,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> List[EmployeeDocumentOut]:
    rows = (
        (
            await db.execute(
                select(EmployeeDocument)
                .options(selectinload(EmployeeDocument.uploaded_by))
                .where(EmployeeDocument.user_id == user_id)
                .order_by(EmployeeDocument.uploaded_at.desc())
            )
        )
        .scalars()
        .all()
    )
    return [
        EmployeeDocumentOut(
            id=d.id,
            user_id=d.user_id,
            doc_type=d.doc_type,
            title=d.title,
            file_url=d.file_url,
            uploaded_by_name=d.uploaded_by.full_name,
            uploaded_at=d.uploaded_at,
        )
        for d in rows
    ]


@router.post(
    "/{user_id}/documents",
    response_model=EmployeeDocumentOut,
    status_code=status.HTTP_201_CREATED,
)
async def add_employee_document(
    user_id: uuid.UUID,
    payload: EmployeeDocumentCreate,
    current_user: User = Depends(require_permission("users:manage")),
    db: AsyncSession = Depends(get_db),
) -> EmployeeDocumentOut:
    doc = EmployeeDocument(
        user_id=user_id,
        doc_type=payload.doc_type,
        title=payload.title.strip(),
        file_url=payload.file_url.strip(),
        uploaded_by_id=current_user.id,
    )
    db.add(doc)
    await db.commit()
    await db.refresh(doc)
    return EmployeeDocumentOut(
        id=doc.id,
        user_id=doc.user_id,
        doc_type=doc.doc_type,
        title=doc.title,
        file_url=doc.file_url,
        uploaded_by_name=current_user.full_name,
        uploaded_at=doc.uploaded_at,
    )


@router.get("/{user_id}/performance", response_model=List[PerformanceReviewOut])
async def list_employee_performance(
    user_id: uuid.UUID,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> List[PerformanceReviewOut]:
    rows = (
        (
            await db.execute(
                select(PerformanceReview)
                .options(
                    selectinload(PerformanceReview.employee),
                    selectinload(PerformanceReview.reviewed_by),
                )
                .where(PerformanceReview.user_id == user_id)
                .order_by(PerformanceReview.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    return [
        PerformanceReviewOut(
            id=r.id,
            user_id=r.user_id,
            employee_name=r.employee.full_name,
            review_cycle=r.review_cycle,
            goals_json=r.goals_json or [],
            self_assessment=r.self_assessment,
            manager_feedback=r.manager_feedback,
            rating=r.rating,
            reviewed_by_name=r.reviewed_by.full_name if r.reviewed_by else None,
            status=r.status,
            created_at=r.created_at,
            updated_at=r.updated_at,
        )
        for r in rows
    ]


@router.post(
    "/performance",
    response_model=PerformanceReviewOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_performance_review(
    payload: PerformanceReviewCreate,
    current_user: User = Depends(require_permission("users:manage")),
    db: AsyncSession = Depends(get_db),
) -> PerformanceReviewOut:
    emp = (
        await db.execute(select(User).where(User.id == payload.user_id))
    ).scalar_one_or_none()
    if not emp:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Employee not found."
        )
    rev = PerformanceReview(
        user_id=payload.user_id,
        review_cycle=payload.review_cycle.strip(),
        goals_json=payload.goals_json,
        status="DRAFT",
    )
    db.add(rev)
    await db.commit()
    await db.refresh(rev)
    return PerformanceReviewOut(
        id=rev.id,
        user_id=rev.user_id,
        employee_name=emp.full_name,
        review_cycle=rev.review_cycle,
        goals_json=rev.goals_json,
        status=rev.status,
        created_at=rev.created_at,
        updated_at=rev.updated_at,
    )


@router.patch(
    "/performance/{review_id}/self-assess", response_model=PerformanceReviewOut
)
async def submit_self_assessment(
    review_id: uuid.UUID,
    payload: SelfAssessmentSubmitRequest,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> PerformanceReviewOut:
    rev = (
        await db.execute(
            select(PerformanceReview)
            .options(selectinload(PerformanceReview.employee))
            .where(PerformanceReview.id == review_id)
        )
    ).scalar_one_or_none()
    if not rev or rev.user_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can only submit self-assessments for your own review.",
        )
    rev.self_assessment = payload.self_assessment.strip()
    rev.status = "SELF_SUBMITTED"
    await db.commit()
    return PerformanceReviewOut(
        id=rev.id,
        user_id=rev.user_id,
        employee_name=rev.employee.full_name,
        review_cycle=rev.review_cycle,
        goals_json=rev.goals_json,
        self_assessment=rev.self_assessment,
        manager_feedback=rev.manager_feedback,
        rating=rev.rating,
        status=rev.status,
        created_at=rev.created_at,
        updated_at=rev.updated_at,
    )


@router.patch("/performance/{review_id}/review", response_model=PerformanceReviewOut)
async def submit_manager_review(
    review_id: uuid.UUID,
    payload: ManagerReviewSubmitRequest,
    current_user: User = Depends(require_permission("users:manage")),
    db: AsyncSession = Depends(get_db),
) -> PerformanceReviewOut:
    rev = (
        await db.execute(
            select(PerformanceReview)
            .options(selectinload(PerformanceReview.employee))
            .where(PerformanceReview.id == review_id)
        )
    ).scalar_one_or_none()
    if not rev:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Performance review not found."
        )
    rev.manager_feedback = payload.manager_feedback.strip()
    rev.rating = payload.rating
    rev.reviewed_by_id = current_user.id
    rev.status = "REVIEWED"
    await db.commit()
    return PerformanceReviewOut(
        id=rev.id,
        user_id=rev.user_id,
        employee_name=rev.employee.full_name,
        review_cycle=rev.review_cycle,
        goals_json=rev.goals_json,
        self_assessment=rev.self_assessment,
        manager_feedback=rev.manager_feedback,
        rating=rev.rating,
        reviewed_by_name=current_user.full_name,
        status=rev.status,
        created_at=rev.created_at,
        updated_at=rev.updated_at,
    )
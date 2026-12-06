import math
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

from fastapi import HTTPException, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.apqp import DMPActivity, Project, ProjectGate
from app.models.identity import User
from app.models.requirements import ProjectRequirement, RequirementAuditLog
from app.schemas.requirements import (
    KPIMetricCard,
    PaginatedRequirementsResponse,
    RequirementActivityLinkageOut,
    RequirementConvertRequest,
    RequirementCreateRequest,
    RequirementOut,
    RequirementReviewRequest,
    RequirementsOverviewResponse,
    RequirementsTrendPoint,
    RequirementStatusSlice,
    RequirementUpdateRequest,
)


class RequirementsService:
    """Manages project-scoped requirements, KPI analytics, DMP activity linkage metrics, review workflows, and DMP conversion."""

    @staticmethod
    def _base_load_options():
        return (
            selectinload(ProjectRequirement.requested_by),
            selectinload(ProjectRequirement.assigned_reviewer),
            selectinload(ProjectRequirement.reviewed_by),
        )

    @staticmethod
    async def generate_req_code(db: AsyncSession, project_id: uuid.UUID) -> str:
        stmt = select(func.count(ProjectRequirement.id)).where(
            ProjectRequirement.project_id == project_id
        )
        seq = (await db.execute(stmt)).scalar_one() + 1
        candidate = f"REQ-{seq:04d}"

        while (
            await db.execute(
                select(ProjectRequirement.id).where(
                    ProjectRequirement.project_id == project_id,
                    ProjectRequirement.req_code == candidate,
                )
            )
        ).scalar_one_or_none():
            seq += 1
            candidate = f"REQ-{seq:04d}"
        return candidate

    @staticmethod
    def _calc_delta_pct(current_window: int, previous_window: int) -> float:
        if previous_window == 0:
            return 100.0 if current_window > 0 else 0.0
        return round(((current_window - previous_window) / previous_window) * 100.0, 1)

    @classmethod
    async def get_overview(
        cls,
        db: AsyncSession,
        project: Project,
        trend_days: int = 30,
    ) -> RequirementsOverviewResponse:
        today = datetime.now(timezone.utc).date()
        cur_start = today - timedelta(days=29)
        prev_start = today - timedelta(days=59)
        prev_end = today - timedelta(days=30)

        stmt = (
            select(ProjectRequirement)
            .options(*cls._base_load_options())
            .where(ProjectRequirement.project_id == project.id)
            .order_by(
                ProjectRequirement.requested_on.desc(),
                ProjectRequirement.created_at.desc(),
            )
        )
        all_reqs = list((await db.execute(stmt)).scalars().all())
        active_reqs = [r for r in all_reqs if r.status != "ARCHIVED"]

        def _window_counts(predicate) -> Tuple[int, int, int]:
            total = sum(1 for r in active_reqs if predicate(r))
            cur = sum(
                1
                for r in active_reqs
                if predicate(r) and cur_start <= r.requested_on <= today
            )
            prev = sum(
                1
                for r in active_reqs
                if predicate(r) and prev_start <= r.requested_on <= prev_end
            )
            return total, cur, prev

        tot_all, cur_all, prev_all = _window_counts(lambda _: True)
        tot_pend, cur_pend, prev_pend = _window_counts(
            lambda r: r.status in ("PENDING_REVIEW", "IN_REVIEW")
        )
        tot_app, cur_app, prev_app = _window_counts(lambda r: r.status == "APPROVED")
        tot_rej, cur_rej, prev_rej = _window_counts(lambda r: r.status == "REJECTED")
        tot_conv, cur_conv, prev_conv = _window_counts(lambda r: r.is_converted)

        kpis: Dict[str, KPIMetricCard] = {
            "total_requirements": KPIMetricCard(
                count=tot_all, delta_pct=cls._calc_delta_pct(cur_all, prev_all)
            ),
            "pending_review": KPIMetricCard(
                count=tot_pend, delta_pct=cls._calc_delta_pct(cur_pend, prev_pend)
            ),
            "approved": KPIMetricCard(
                count=tot_app, delta_pct=cls._calc_delta_pct(cur_app, prev_app)
            ),
            "rejected": KPIMetricCard(
                count=tot_rej, delta_pct=cls._calc_delta_pct(cur_rej, prev_rej)
            ),
            "converted_to_projects": KPIMetricCard(
                count=tot_conv, delta_pct=cls._calc_delta_pct(cur_conv, prev_conv)
            ),
        }

        # Requirement Tab <-> Activity Monitoring Linkage
        linked_ids = [
            r.converted_dmp_activity_id
            for r in active_reqs
            if r.converted_dmp_activity_id
        ]
        if linked_ids:
            linked_acts = (
                await db.execute(select(DMPActivity).where(DMPActivity.id.in_(linked_ids)))
            ).scalars().all()
        else:
            linked_acts = (
                await db.execute(
                    select(DMPActivity).where(
                        DMPActivity.project_id == project.id,
                        DMPActivity.is_applicable.is_(True),
                    )
                )
            ).scalars().all()

        planned_cnt = sum(1 for a in linked_acts if a.is_applicable and a.status != "NA")
        on_time_cnt = sum(1 for a in linked_acts if a.status == "COMPLETED")
        closed_delay_cnt = sum(1 for a in linked_acts if a.status == "CLOSED_WITH_DELAY")
        overdue_act_cnt = sum(
            1
            for a in linked_acts
            if a.status == "DELAYED"
            or (
                a.is_applicable
                and a.status not in ("COMPLETED", "CLOSED_WITH_DELAY", "NA")
                and a.plan_end_date is not None
                and a.plan_end_date < today
            )
        )

        activity_linkage = RequirementActivityLinkageOut(
            total_planned_activity=planned_cnt,
            on_time_completed=on_time_cnt,
            closed_with_delay=closed_delay_cnt,
            overdue=overdue_act_cnt,
        )

        trend_start = today - timedelta(days=trend_days - 1)
        counts_by_day: Dict[date, int] = {}
        for r in active_reqs:
            if trend_start <= r.requested_on <= today:
                counts_by_day[r.requested_on] = counts_by_day.get(r.requested_on, 0) + 1

        step = max(1, trend_days // 10)
        trend_series: List[RequirementsTrendPoint] = []
        cursor = trend_start
        while cursor <= today:
            bucket_end = min(today, cursor + timedelta(days=step - 1))
            bucket_sum = sum(
                counts_by_day.get(cursor + timedelta(days=offset), 0)
                for offset in range((bucket_end - cursor).days + 1)
            )
            trend_series.append(
                RequirementsTrendPoint(
                    date=bucket_end.isoformat(),
                    label=f"{bucket_end.strftime('%b')} {bucket_end.day}",
                    count=bucket_sum,
                )
            )
            cursor += timedelta(days=step)

        draft_cnt = sum(1 for r in active_reqs if r.status == "DRAFT")
        denom = max(1, tot_all)
        status_breakdown = [
            RequirementStatusSlice(
                status="APPROVED",
                label="Approved",
                count=tot_app,
                percentage=round((tot_app / denom) * 100, 1) if tot_all else 0.0,
            ),
            RequirementStatusSlice(
                status="PENDING_REVIEW",
                label="Pending Review",
                count=tot_pend,
                percentage=round((tot_pend / denom) * 100, 1) if tot_all else 0.0,
            ),
            RequirementStatusSlice(
                status="REJECTED",
                label="Rejected",
                count=tot_rej,
                percentage=round((tot_rej / denom) * 100, 1) if tot_all else 0.0,
            ),
            RequirementStatusSlice(
                status="DRAFT",
                label="Draft",
                count=draft_cnt,
                percentage=round((draft_cnt / denom) * 100, 1) if tot_all else 0.0,
            ),
        ]

        recent = [RequirementOut.model_validate(r) for r in active_reqs[:10]]

        return RequirementsOverviewResponse(
            project_id=project.id,
            project_code=project.project_code,
            trend_days=trend_days,
            kpis=kpis,
            activity_linkage=activity_linkage,
            trend_series=trend_series,
            status_breakdown=status_breakdown,
            recent_requirements=recent,
        )

    @classmethod
    async def list_requirements(
        cls,
        db: AsyncSession,
        project_id: uuid.UUID,
        status_filter: Optional[str] = None,
        priority: Optional[str] = None,
        category: Optional[str] = None,
        search: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> PaginatedRequirementsResponse:
        filters = [ProjectRequirement.project_id == project_id]

        if status_filter:
            statuses = [s.strip().upper() for s in status_filter.split(",") if s.strip()]
            if statuses:
                filters.append(ProjectRequirement.status.in_(statuses))
        else:
            filters.append(ProjectRequirement.status != "ARCHIVED")

        if priority:
            filters.append(ProjectRequirement.priority == priority.strip().upper())
        if category:
            filters.append(ProjectRequirement.category == category.strip().upper())
        if search and search.strip():
            term = f"%{search.strip()}%"
            filters.append(
                or_(
                    ProjectRequirement.req_code.ilike(term),
                    ProjectRequirement.title.ilike(term),
                    ProjectRequirement.part_number_ref.ilike(term),
                )
            )

        total = (
            await db.execute(select(func.count(ProjectRequirement.id)).where(*filters))
        ).scalar_one()

        stmt = (
            select(ProjectRequirement)
            .options(*cls._base_load_options())
            .where(*filters)
            .order_by(
                ProjectRequirement.requested_on.desc(),
                ProjectRequirement.created_at.desc(),
            )
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        rows = (await db.execute(stmt)).scalars().all()

        return PaginatedRequirementsResponse(
            items=[RequirementOut.model_validate(r) for r in rows],
            total=total,
            page=page,
            page_size=page_size,
            total_pages=max(1, math.ceil(total / page_size)),
        )

    @classmethod
    async def create_requirement(
        cls,
        db: AsyncSession,
        project: Project,
        payload: RequirementCreateRequest,
        actor: User,
    ) -> ProjectRequirement:
        req_code = await cls.generate_req_code(db, project.id)
        initial_status = "PENDING_REVIEW" if payload.submit_immediately else "DRAFT"

        req = ProjectRequirement(
            project_id=project.id,
            req_code=req_code,
            title=payload.title.strip(),
            description=payload.description,
            part_number_ref=payload.part_number_ref,
            category=payload.category,
            priority=payload.priority,
            status=initial_status,
            requested_by_id=actor.id,
            assigned_reviewer_id=payload.assigned_reviewer_id,
            requested_on=datetime.now(timezone.utc).date(),
            target_due_date=payload.target_due_date,
        )
        db.add(req)
        await db.flush()

        db.add(
            RequirementAuditLog(
                requirement_id=req.id,
                action="CREATED",
                from_status=None,
                to_status=initial_status,
                actor_id=actor.id,
                remarks=f"Created {req_code} ({payload.priority} priority)",
            )
        )
        await db.commit()

        stmt = (
            select(ProjectRequirement)
            .options(*cls._base_load_options())
            .where(ProjectRequirement.id == req.id)
        )
        return (await db.execute(stmt)).scalar_one()

    @classmethod
    async def update_requirement(
        cls,
        db: AsyncSession,
        req: ProjectRequirement,
        payload: RequirementUpdateRequest,
        actor: User,
    ) -> ProjectRequirement:
        if req.status == "ARCHIVED":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot edit an archived requirement. Restore it first.",
            )

        prev_status = req.status
        update_data = payload.model_dump(exclude_unset=True)
        submit_flag = update_data.pop("submit_for_review", None)

        for field, val in update_data.items():
            setattr(req, field, val)

        action = "UPDATED"
        if submit_flag and req.status in ("DRAFT", "REJECTED"):
            req.status = "PENDING_REVIEW"
            action = "SUBMITTED_FOR_REVIEW"

        db.add(
            RequirementAuditLog(
                requirement_id=req.id,
                action=action,
                from_status=prev_status,
                to_status=req.status,
                actor_id=actor.id,
                remarks="Requirement details updated",
            )
        )
        await db.commit()

        stmt = (
            select(ProjectRequirement)
            .options(*cls._base_load_options())
            .where(ProjectRequirement.id == req.id)
        )
        return (await db.execute(stmt)).scalar_one()

    @classmethod
    async def review_requirement(
        cls,
        db: AsyncSession,
        req: ProjectRequirement,
        payload: RequirementReviewRequest,
        actor: User,
    ) -> ProjectRequirement:
        if req.status not in ("PENDING_REVIEW", "IN_REVIEW", "DRAFT"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Cannot review a requirement currently in '{req.status}' status.",
            )

        if payload.decision == "REJECTED" and not (
            payload.remarks and payload.remarks.strip()
        ):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Review remarks are mandatory when rejecting a requirement.",
            )

        prev_status = req.status
        req.status = payload.decision
        req.reviewed_by_id = actor.id
        req.reviewed_at = datetime.now(timezone.utc)
        if payload.remarks is not None:
            req.review_remarks = payload.remarks

        db.add(
            RequirementAuditLog(
                requirement_id=req.id,
                action=payload.decision,
                from_status=prev_status,
                to_status=payload.decision,
                actor_id=actor.id,
                remarks=payload.remarks,
            )
        )
        await db.commit()

        stmt = (
            select(ProjectRequirement)
            .options(*cls._base_load_options())
            .where(ProjectRequirement.id == req.id)
        )
        return (await db.execute(stmt)).scalar_one()

    @classmethod
    async def convert_requirement(
        cls,
        db: AsyncSession,
        req: ProjectRequirement,
        payload: RequirementConvertRequest,
        actor: User,
    ) -> ProjectRequirement:
        if req.status != "APPROVED":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Only APPROVED requirements can be converted to downstream DMP execution.",
            )

        dmp_activity_id: Optional[uuid.UUID] = req.converted_dmp_activity_id

        if payload.create_dmp_activity and not dmp_activity_id:
            gate = (
                await db.execute(
                    select(ProjectGate).where(
                        ProjectGate.project_id == req.project_id,
                        ProjectGate.gate_number == payload.target_gate_number,
                    )
                )
            ).scalar_one_or_none()
            if not gate:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Gate {payload.target_gate_number} not found for this project.",
                )

            max_sno = (
                await db.execute(
                    select(func.coalesce(func.max(DMPActivity.serial_no), 0)).where(
                        DMPActivity.gate_id == gate.id
                    )
                )
            ).scalar_one()

            activity = DMPActivity(
                project_id=req.project_id,
                gate_id=gate.id,
                serial_no=max_sno + 1,
                apqp_sno=req.req_code,
                activity_name=f"[{req.req_code}] {req.title}",
                is_applicable=True,
                is_mandatory=True,
                owner_user_id=payload.owner_user_id or actor.id,
                plan_start_date=payload.plan_start_date,
                plan_end_date=payload.plan_end_date or req.target_due_date,
                status="NOT_STARTED",
                remarks=payload.remarks or req.description,
            )
            db.add(activity)
            await db.flush()
            dmp_activity_id = activity.id

        req.is_converted = True
        req.converted_dmp_activity_id = dmp_activity_id
        req.converted_at = datetime.now(timezone.utc)

        db.add(
            RequirementAuditLog(
                requirement_id=req.id,
                action="CONVERTED",
                from_status=req.status,
                to_status=req.status,
                actor_id=actor.id,
                remarks=payload.remarks
                or f"Converted {req.req_code} to Gate {payload.target_gate_number} DMP execution",
                metadata_json={
                    "target_gate_number": payload.target_gate_number,
                    "dmp_activity_id": str(dmp_activity_id) if dmp_activity_id else None,
                },
            )
        )
        await db.commit()

        stmt = (
            select(ProjectRequirement)
            .options(*cls._base_load_options())
            .where(ProjectRequirement.id == req.id)
        )
        return (await db.execute(stmt)).scalar_one()
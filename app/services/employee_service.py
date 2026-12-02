import math
import uuid
from datetime import date, datetime, timezone
from typing import Dict, List, Optional

from fastapi import HTTPException, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.apqp import (
    DMPActivity,
    Observation,
    Project,
    ProjectChecklist,
    ProjectGate,
)
from app.models.audit import AdminAuditLog
from app.models.employee import WorkShift
from app.models.identity import TeamMember, User
from app.models.requirements import ProjectRequirement, RequirementAuditLog
from app.schemas.employee import (
    AssignedWorkItemOut,
    EmployeeListItemOut,
    EmployeeProfilePatchRequest,
    EmployeeProjectAllocationOut,
    EmployeeWorkHistoryItemOut,
    EmployeeWorkspaceResponse,
    PaginatedEmployeesResponse,
    WorkloadBreakdownOut,
    WorkShiftOut,
)


class EmployeeWorkspaceService:
    """Aggregates employee HR profile metadata with live APQP workload, projects, and history."""

    @staticmethod
    def _compute_experience_years(joining_date: Optional[date]) -> Optional[float]:
        if not joining_date:
            return None
        today = datetime.now(timezone.utc).date()
        days = max(0, (today - joining_date).days)
        return round(days / 365.25, 1)

    @classmethod
    async def list_employees(
        cls,
        db: AsyncSession,
        plant_scope: str,
        search: Optional[str] = None,
        department: Optional[str] = None,
        plant_filter: Optional[str] = None,
        is_active: Optional[bool] = None,
        page: int = 1,
        page_size: int = 8,
    ) -> PaginatedEmployeesResponse:
        filters = [User.is_deleted.is_(False)]

        if plant_scope != "ALL":
            filters.append(User.plant_location.in_([plant_scope, "ALL"]))
        elif plant_filter and plant_filter != "ALL":
            filters.append(User.plant_location == plant_filter.upper())

        if department and department != "ALL":
            filters.append(User.department.ilike(f"%{department.strip()}%"))

        if is_active is not None:
            filters.append(User.is_active.is_(is_active))

        if search and search.strip():
            term = f"%{search.strip()}%"
            filters.append(
                or_(
                    User.full_name.ilike(term),
                    User.employee_id.ilike(term),
                    User.email.ilike(term),
                    User.designation.ilike(term),
                )
            )

        total = (
            await db.execute(select(func.count(User.id)).where(*filters))
        ).scalar_one()

        stmt = (
            select(User)
            .options(selectinload(User.role))
            .where(*filters)
            .order_by(User.employee_id.asc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        users = (await db.execute(stmt)).scalars().all()
        user_ids = [u.id for u in users]

        # Batch count active & overdue DMP tasks for visible page
        active_map: Dict[uuid.UUID, int] = {}
        overdue_map: Dict[uuid.UUID, int] = {}
        if user_ids:
            act_rows = (
                await db.execute(
                    select(DMPActivity.owner_user_id, DMPActivity.status).where(
                        DMPActivity.owner_user_id.in_(user_ids),
                        DMPActivity.is_applicable.is_(True),
                    )
                )
            ).all()
            for uid, st in act_rows:
                if uid and st in ("NOT_STARTED", "IN_PROGRESS", "DELAYED"):
                    active_map[uid] = active_map.get(uid, 0) + 1
                if uid and st == "DELAYED":
                    overdue_map[uid] = overdue_map.get(uid, 0) + 1

        items = [
            EmployeeListItemOut(
                id=u.id,
                employee_id=u.employee_id,
                email=u.email,
                full_name=u.full_name,
                designation=u.designation,
                department=u.department,
                plant_location=u.plant_location,
                work_location=u.work_location,
                employment_type=u.employment_type,
                is_active=u.is_active,
                role_name=u.role.name,
                active_tasks_count=active_map.get(u.id, 0),
                overdue_tasks_count=overdue_map.get(u.id, 0),
            )
            for u in users
        ]

        return PaginatedEmployeesResponse(
            items=items,
            total=total,
            page=page,
            page_size=page_size,
            total_pages=max(1, math.ceil(total / page_size)),
        )

    @classmethod
    async def get_employee_workspace(
        cls, db: AsyncSession, user_id: uuid.UUID
    ) -> EmployeeWorkspaceResponse:
        stmt = (
            select(User)
            .options(
                selectinload(User.role),
                selectinload(User.upline_manager),
                selectinload(User.work_shift),
                selectinload(User.team_memberships).selectinload(TeamMember.team),
            )
            .where(User.id == user_id, User.is_deleted.is_(False))
        )
        user = (await db.execute(stmt)).scalar_one_or_none()
        if not user:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Employee not found."
            )

        # 1. Fetch DMP Activities assigned to this employee
        dmp_stmt = (
            select(DMPActivity)
            .options(
                selectinload(DMPActivity.gate).selectinload(ProjectGate.project),
            )
            .where(
                DMPActivity.owner_user_id == user.id,
                DMPActivity.is_applicable.is_(True),
            )
            .order_by(DMPActivity.updated_at.desc())
        )
        dmp_activities = (await db.execute(dmp_stmt)).scalars().all()

        # 2. Fetch Open/Overdue Observation Tickets assigned to this employee
        obs_stmt = (
            select(Observation)
            .options(
                selectinload(Observation.project),
                selectinload(Observation.checklist).selectinload(ProjectChecklist.gate),
            )
            .where(Observation.assigned_to_id == user.id)
            .order_by(Observation.target_date.asc())
        )
        observations = (await db.execute(obs_stmt)).scalars().all()

        # 3. Fetch Requirements assigned for review
        req_stmt = (
            select(ProjectRequirement)
            .options(selectinload(ProjectRequirement.project))
            .where(
                or_(
                    ProjectRequirement.assigned_reviewer_id == user.id,
                    ProjectRequirement.requested_by_id == user.id,
                ),
                ProjectRequirement.status != "ARCHIVED",
            )
            .order_by(ProjectRequirement.updated_at.desc())
        )
        requirements = (await db.execute(req_stmt)).scalars().all()

        # Compute Workload Donut & Activity Status Bar Chart
        in_progress_cnt = sum(1 for a in dmp_activities if a.status == "IN_PROGRESS")
        completed_cnt = sum(
            1 for a in dmp_activities if a.status in ("COMPLETED", "CLOSED_WITH_DELAY")
        ) + sum(1 for o in observations if o.status == "CLOSED")
        pending_cnt = sum(1 for a in dmp_activities if a.status == "NOT_STARTED") + sum(
            1 for o in observations if o.status == "OPEN"
        )
        overdue_cnt = sum(1 for a in dmp_activities if a.status == "DELAYED") + sum(
            1 for o in observations if o.status == "OVERDUE"
        )

        total_activities = in_progress_cnt + completed_cnt + pending_cnt + overdue_cnt
        active_load = in_progress_cnt + pending_cnt + overdue_cnt
        # Capacity index capped at 100% (assumes 15 concurrent active items = 100% capacity)
        workload_pct = (
            min(100, round((active_load / 15) * 100)) if active_load > 0 else 0
        )

        workload = WorkloadBreakdownOut(
            workload_pct=workload_pct,
            total_activities=total_activities,
            in_progress_count=in_progress_cnt,
            completed_count=completed_cnt,
            pending_count=pending_cnt,
            overdue_count=overdue_cnt,
        )

        # 4. Compute Project Allocations (Owned projects + CFT projects + Task projects)
        project_roles: Dict[uuid.UUID, str] = {}
        project_map: Dict[uuid.UUID, Project] = {}

        owned_projects = (
            (
                await db.execute(
                    select(Project).where(Project.responsible_dsn_id == user.id)
                )
            )
            .scalars()
            .all()
        )
        for p in owned_projects:
            project_map[p.id] = p
            project_roles[p.id] = "DMP Owner"

        team_ids = [
            tm.team_id
            for tm in user.team_memberships
            if tm.team and tm.team.is_active
        ]
        if team_ids:
            cft_projects = (
                (
                    await db.execute(
                        select(Project).where(Project.team_id.in_(team_ids))
                    )
                )
                .scalars()
                .all()
            )
            for p in cft_projects:
                project_map[p.id] = p
                project_roles.setdefault(p.id, "CFT Member")

        for act in dmp_activities:
            proj = act.gate.project
            project_map[proj.id] = proj
            project_roles.setdefault(proj.id, "Task Assignee")

        allocations: List[EmployeeProjectAllocationOut] = []
        for pid, proj in list(project_map.items())[:10]:
            proj_acts = [a for a in dmp_activities if a.project_id == pid]
            if proj_acts:
                done = sum(
                    1
                    for a in proj_acts
                    if a.status in ("COMPLETED", "CLOSED_WITH_DELAY")
                )
                alloc_pct = round((done / len(proj_acts)) * 100)
            else:
                alloc_pct = int(round(float(proj.project_rating)))

            allocations.append(
                EmployeeProjectAllocationOut(
                    project_id=proj.id,
                    project_code=proj.project_code,
                    customer_name=proj.customer_name,
                    model_name=proj.model_name,
                    plant_location=proj.plant_location,
                    current_gate_number=proj.current_gate_number,
                    project_grade=proj.project_grade,
                    role_in_project=project_roles[pid],
                    allocation_pct=alloc_pct,
                )
            )

        # 5. Build Recent Assigned Activities
        assigned_items: List[AssignedWorkItemOut] = []
        status_label_map = {
            "IN_PROGRESS": "In Progress",
            "NOT_STARTED": "Pending",
            "COMPLETED": "Completed",
            "CLOSED_WITH_DELAY": "Completed",
            "DELAYED": "Overdue",
            "OPEN": "Pending",
            "OVERDUE": "Overdue",
            "CLOSED": "Completed",
        }

        for act in dmp_activities[:10]:
            proj = act.gate.project
            assigned_items.append(
                AssignedWorkItemOut(
                    id=act.id,
                    source_type="DMP_ACTIVITY",
                    title=act.activity_name,
                    project_id=proj.id,
                    project_code=proj.project_code,
                    gate_label=f"{proj.project_code} (G-{act.gate.gate_number})",
                    due_date=act.plan_end_date,
                    status=status_label_map.get(act.status, act.status),
                )
            )

        for obs in observations[:5]:
            gate_num = (
             obs.checklist.gate.gate_number
             if obs.checklist and obs.checklist.gate
             else obs.project.current_gate_number
         )
            assigned_items.append(
                AssignedWorkItemOut(
                    id=obs.id,
                    source_type="OBSERVATION_TICKET",
                    title=f"[{obs.ticket_number}] {obs.issue_description}",
                    project_id=obs.project.id,
                    project_code=obs.project.project_code,
                    gate_label=f"{obs.project.project_code} (G-{gate_num})",
                    due_date=obs.target_date,
                    status=status_label_map.get(obs.status, obs.status),
                )
            )

        for req in requirements[:5]:
            assigned_items.append(
                AssignedWorkItemOut(
                    id=req.id,
                    source_type="REQUIREMENT_REVIEW",
                    title=f"[{req.req_code}] {req.title}",
                    project_id=req.project.id,
                    project_code=req.project.project_code,
                    gate_label=f"{req.project.project_code} (Req)",
                    due_date=req.target_due_date,
                    status="Pending"
                    if req.status in ("PENDING_REVIEW", "IN_REVIEW")
                    else req.status.title(),
                )
            )

        # 6. Build Chronological Work History Stream
        history_entries: List[EmployeeWorkHistoryItemOut] = []
        req_logs = (
            (
                await db.execute(
                    select(RequirementAuditLog)
                    .options(selectinload(RequirementAuditLog.requirement))
                    .where(RequirementAuditLog.actor_id == user.id)
                    .order_by(RequirementAuditLog.created_at.desc())
                    .limit(10)
                )
            )
            .scalars()
            .all()
        )
        for rl in req_logs:
            history_entries.append(
                EmployeeWorkHistoryItemOut(
                    id=str(rl.id),
                    event_date=rl.created_at.date().isoformat(),
                    activity_title=f"{rl.requirement.req_code} — {rl.action.replace('_', ' ').title()}",
                    remarks=rl.remarks or rl.requirement.title,
                    source="REQUIREMENTS",
                )
            )

        admin_logs = (
            (
                await db.execute(
                    select(AdminAuditLog)
                    .where(
                        or_(
                            AdminAuditLog.actor_user_id == user.id,
                            AdminAuditLog.target_user_id == user.id,
                        )
                    )
                    .order_by(AdminAuditLog.created_at.desc())
                    .limit(10)
                )
            )
            .scalars()
            .all()
        )
        for al in admin_logs:
            history_entries.append(
                EmployeeWorkHistoryItemOut(
                    id=str(al.id),
                    event_date=al.created_at.date().isoformat(),
                    activity_title=al.action.replace("_", " ").title(),
                    remarks=str(al.details.get("reason") or "Account / Hierarchy event"),
                    source="IAM_AUDIT",
                )
            )

        history_entries.sort(key=lambda x: x.event_date, reverse=True)

        teams_out = [
            {
                "team_id": str(tm.team.id),
                "team_name": tm.team.name,
                "plant_location": tm.team.plant_location,
                "discipline": tm.discipline,
            }
            for tm in user.team_memberships
            if tm.team and tm.team.is_active
        ]

        return EmployeeWorkspaceResponse(
            id=user.id,
            employee_id=user.employee_id,
            email=user.email,
            full_name=user.full_name,
            designation=user.designation,
            department=user.department,
            phone_number=user.phone_number,
            emergency_contact_name=user.emergency_contact_name,
            emergency_contact_phone=user.emergency_contact_phone,
            plant_location=user.plant_location,
            work_location=user.work_location,
            joining_date=user.joining_date,
            experience_years=cls._compute_experience_years(user.joining_date),
            employment_type=user.employment_type,
            is_active=user.is_active,
            role_id=user.role_id,
            role_name=user.role.name,
            upline_manager_id=user.upline_manager_id,
            upline_manager_name=(
                user.upline_manager.full_name if user.upline_manager else None
            ),
            shift=WorkShiftOut.model_validate(user.work_shift)
            if user.work_shift
            else None,
            teams=teams_out,
            workload=workload,
            active_projects_count=len(project_map),
            project_allocations=allocations,
            recent_assigned_activities=assigned_items[:12],
            work_history=history_entries[:12],
        )

    @classmethod
    async def update_employee_profile(
        cls,
        db: AsyncSession,
        user_id: uuid.UUID,
        payload: EmployeeProfilePatchRequest,
        actor: User,
    ) -> EmployeeWorkspaceResponse:
        user = (
            await db.execute(
                select(User).where(User.id == user_id, User.is_deleted.is_(False))
            )
        ).scalar_one_or_none()
        if not user:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Employee not found."
            )

        updates = payload.model_dump(exclude_unset=True)
        if "upline_manager_id" in updates and updates["upline_manager_id"] == user.id:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="An employee cannot report to themselves.",
            )

        for field, val in updates.items():
            setattr(user, field, val)

        db.add(
            AdminAuditLog(
                actor_user_id=actor.id,
                target_user_id=user.id,
                action="EMPLOYEE_PROFILE_UPDATED",
                details={"updated_fields": list(updates.keys())},
            )
        )
        await db.commit()
        return await cls.get_employee_workspace(db, user.id)
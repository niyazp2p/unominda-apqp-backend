import uuid
from datetime import date, datetime, timezone
from typing import Dict, List, Optional, Tuple

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.apqp import (
    ChecklistResponse,
    DMPActivity,
    DMPRevision,
    GateTransitionLog,
    Observation,
    Project,
    ProjectChecklist,
    ProjectGate,
    ProjectMilestone,
)
from app.models.identity import User
from app.schemas.apqp import (
    DMPActivityOut,
    DMPGateSectionOut,
    DMPRevisionOut,
    MilestoneOut,
    ProjectDMPResponse,
    UserRefOut,
    WeekBucketOut,
)

MONTH_ABBR = [
    "",
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
]

BASELINE_PLAN_FIELDS = {
    "apqp_sno",
    "activity_name",
    "department",
    "is_applicable",
    "depends_on_activity_id",
    "plan_start_date",
    "plan_end_date",
}

EXECUTION_FIELDS = {
    "actual_start_date",
    "actual_end_date",
    "progress_pct",
    "is_blocker",
    "blocker_reason",
    "document_url",
    "status",
    "remarks",
}


class DMPService:
    """Core Gantt Week-Bucket calculator, DMP baseline protection engine, and snapshot manager."""

    @staticmethod
    def assert_can_edit_plan(project: Project, actor: User) -> None:
        """
        Enforces Req #3 & #6:
          - Only ADMIN_1 or SUPER_ADMIN can edit planned baseline fields.
          - Once APPROVED_BASELINE is locked, ONLY SUPER_ADMIN can alter baseline dates/scope.
        """
        role_name = actor.role.name
        if role_name == "SUPER_ADMIN":
            return
        if role_name != "ADMIN_1":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only Admin or Super Admin can define or modify planned DMP schedules.",
            )
        if project.dmp_plan_status == "APPROVED_BASELINE":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="This DMP baseline plan is APPROVED and PROTECTED. Only a Super Admin can modify baseline planned dates.",
            )

    @staticmethod
    def assert_can_execute_activity(
        project: Project, activity: Optional[DMPActivity], actor: User
    ) -> None:
        """
        Enforces Req #4:
          - Baseline plan must be APPROVED_BASELINE before execution actuals can be recorded.
          - Execution updates are restricted to the assigned project owner (responsible_dsn_id),
            activity owner (owner_user_id), or ADMIN_1 / SUPER_ADMIN.
        """
        if project.dmp_plan_status != "APPROVED_BASELINE":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Execution locked: The planned DMP must be approved by a Super Admin before execution tracking begins.",
            )

        if actor.role.name in ("SUPER_ADMIN", "ADMIN_1"):
            return

        is_project_assignee = project.responsible_dsn_id == actor.id
        is_task_owner = activity is not None and activity.owner_user_id == actor.id
        if not (is_project_assignee or is_task_owner):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied: Only the engineer assigned to this project can fill DMP execution progress.",
            )

    @staticmethod
    def date_to_week_bucket(target_date: Optional[date]) -> Optional[WeekBucketOut]:
        """
        Maps any calendar date to Uno Minda's 4-week-per-month DMP grid:
          Days 1..7   -> W1
          Days 8..14  -> W2
          Days 15..21 -> W3
          Days 22..31 -> W4
        """
        if target_date is None:
            return None

        week_num = min(4, (target_date.day - 1) // 7 + 1)
        short_year = str(target_date.year)[-2:]
        month_label = f"{MONTH_ABBR[target_date.month]}-{short_year}"
        key = f"{target_date.year:04d}-{target_date.month:02d}-W{week_num}"

        return WeekBucketOut(
            key=key,
            year=target_date.year,
            month=target_date.month,
            month_label=month_label,
            week_of_month=week_num,
            week_label=f"W{week_num}",
        )

    @classmethod
    def expand_week_buckets(
        cls,
        start_date: Optional[date],
        end_date: Optional[date],
    ) -> List[WeekBucketOut]:
        """Generates the ordered list of W1-W4 buckets spanned by [start_date, end_date]."""
        if not start_date and not end_date:
            return []

        effective_start = start_date or end_date
        effective_end = end_date or start_date
        assert effective_start is not None and effective_end is not None

        if effective_end < effective_start:
            effective_end = effective_start

        start_bucket = cls.date_to_week_bucket(effective_start)
        end_bucket = cls.date_to_week_bucket(effective_end)
        assert start_bucket is not None and end_bucket is not None

        buckets: List[WeekBucketOut] = []
        year, month, week = start_bucket.year, start_bucket.month, start_bucket.week_of_month

        while (year, month, week) <= (
            end_bucket.year,
            end_bucket.month,
            end_bucket.week_of_month,
        ):
            short_year = str(year)[-2:]
            month_label = f"{MONTH_ABBR[month]}-{short_year}"
            buckets.append(
                WeekBucketOut(
                    key=f"{year:04d}-{month:02d}-W{week}",
                    year=year,
                    month=month,
                    month_label=month_label,
                    week_of_month=week,
                    week_label=f"W{week}",
                )
            )
            week += 1
            if week > 4:
                week = 1
                month += 1
                if month > 12:
                    month = 1
                    year += 1

        return buckets

    @staticmethod
    def compute_activity_metrics(
        activity: DMPActivity,
        today: Optional[date] = None,
    ) -> Tuple[Optional[int], bool]:
        if not activity.is_applicable or activity.status == "NA" or not activity.plan_end_date:
            return None, False

        ref_today = today or datetime.now(timezone.utc).date()

        if activity.actual_end_date:
            slip = (activity.actual_end_date - activity.plan_end_date).days
            return slip, slip > 0

        if activity.plan_end_date < ref_today:
            slip = (ref_today - activity.plan_end_date).days
            return slip, True

        return 0, False

    @staticmethod
    def derive_activity_status(
        activity: DMPActivity,
        explicit_status: Optional[str] = None,
        today: Optional[date] = None,
    ) -> str:
        if not activity.is_applicable or explicit_status == "NA":
            activity.progress_pct = 100
            return "NA"

        if explicit_status == "POSTPONED":
            return "POSTPONED"

        ref_today = today or datetime.now(timezone.utc).date()

        # Completion path
        if (
            activity.actual_end_date
            or activity.progress_pct == 100
            or explicit_status in ("COMPLETED", "CLOSED_WITH_DELAY")
        ):
            if not activity.actual_end_date:
                activity.actual_end_date = ref_today
            if not activity.actual_start_date:
                activity.actual_start_date = activity.plan_start_date or activity.actual_end_date
            activity.progress_pct = 100
            if activity.plan_end_date and activity.actual_end_date > activity.plan_end_date:
                return "CLOSED_WITH_DELAY"
            return "COMPLETED"

        # Active or unstarted path
        if activity.plan_end_date and activity.plan_end_date < ref_today:
            return "DELAYED"

        if activity.actual_start_date or activity.progress_pct > 0 or explicit_status == "IN_PROGRESS":
            if activity.progress_pct == 0:
                activity.progress_pct = 25
            return "IN_PROGRESS"

        return explicit_status or "NOT_STARTED"

    @classmethod
    def serialize_activity(
        cls,
        activity: DMPActivity,
        gate_number: int,
        project: Optional[Project] = None,
    ) -> DMPActivityOut:
        slip_days, is_delayed = cls.compute_activity_metrics(activity)
        owner_ref = UserRefOut.model_validate(activity.owner) if activity.owner else None
        proj_ref = project or getattr(activity, "project", None)
        dep_name = activity.depends_on.activity_name if getattr(activity, "depends_on", None) else None

        return DMPActivityOut(
            id=activity.id,
            project_id=activity.project_id,
            project_code=proj_ref.project_code if proj_ref else None,
            project_name=f"{proj_ref.customer_name} {proj_ref.model_name}" if proj_ref else None,
            gate_id=activity.gate_id,
            gate_number=gate_number,
            serial_no=activity.serial_no,
            apqp_sno=activity.apqp_sno,
            activity_name=activity.activity_name,
            department=activity.department,
            is_applicable=activity.is_applicable,
            is_mandatory=activity.is_mandatory,
            owner=owner_ref,
            depends_on_activity_id=activity.depends_on_activity_id,
            depends_on_activity_name=dep_name,
            plan_start_date=activity.plan_start_date,
            plan_end_date=activity.plan_end_date,
            actual_start_date=activity.actual_start_date,
            actual_end_date=activity.actual_end_date,
            progress_pct=activity.progress_pct,
            is_blocker=activity.is_blocker,
            blocker_reason=activity.blocker_reason,
            document_url=activity.document_url,
            plan_weeks=cls.expand_week_buckets(
                activity.plan_start_date, activity.plan_end_date
            )
            if activity.is_applicable
            else [],
            actual_weeks=cls.expand_week_buckets(
                activity.actual_start_date, activity.actual_end_date
            )
            if activity.is_applicable
            else [],
            slip_days=slip_days,
            is_delayed=is_delayed,
            status=activity.status,
            remarks=activity.remarks,
            updated_at=activity.updated_at,
        )

    @classmethod
    def serialize_milestone(cls, milestone: ProjectMilestone) -> MilestoneOut:
        today = datetime.now(timezone.utc).date()
        slip_days: Optional[int] = None
        computed_status = milestone.status

        if milestone.plan_date:
            if milestone.actual_date:
                slip_days = (milestone.actual_date - milestone.plan_date).days
                if milestone.status == "PENDING":
                    computed_status = "DELAYED" if slip_days > 0 else "COMPLETED"
            elif milestone.plan_date < today and milestone.status not in ("COMPLETED",):
                slip_days = (today - milestone.plan_date).days
                computed_status = "DELAYED"
            else:
                slip_days = 0

        return MilestoneOut(
            id=milestone.id,
            track=milestone.track,
            milestone_code=milestone.milestone_code,
            milestone_label=milestone.milestone_label,
            plan_date=milestone.plan_date,
            actual_date=milestone.actual_date,
            plan_week=cls.date_to_week_bucket(milestone.plan_date),
            actual_week=cls.date_to_week_bucket(milestone.actual_date),
            slip_days=slip_days,
            status=computed_status,
            remarks=milestone.remarks,
        )

    @staticmethod
    def serialize_revision(rev: DMPRevision) -> DMPRevisionOut:
        return DMPRevisionOut(
            id=rev.id,
            revision_number=rev.revision_number,
            revision_note=rev.revision_note,
            revision_date=rev.revision_date,
            prepared_by=UserRefOut.model_validate(rev.prepared_by),
            verified_by=UserRefOut.model_validate(rev.verified_by)
            if rev.verified_by
            else None,
            approved_by=UserRefOut.model_validate(rev.approved_by)
            if rev.approved_by
            else None,
            created_at=rev.created_at,
        )

    @classmethod
    async def sync_gate_rag_from_dmp(
        cls, db: AsyncSession, gate: ProjectGate
    ) -> None:
        if gate.status in ("COMPLETED", "CLOSED_WITH_DELAY"):
            gate.rag_indicator = "GREEN"
            return

        stmt = select(DMPActivity).where(DMPActivity.gate_id == gate.id)
        activities = (await db.execute(stmt)).scalars().all()

        has_delayed = False
        for act in activities:
            _, is_delayed = cls.compute_activity_metrics(act)
            if is_delayed or act.status == "DELAYED":
                has_delayed = True
                break

        gate.rag_indicator = "RED" if has_delayed else "YELLOW"

    @classmethod
    async def submit_dmp_plan(
        cls,
        db: AsyncSession,
        project_id: uuid.UUID,
        actor: User,
        remarks: Optional[str],
        ip_address: str,
    ) -> ProjectDMPResponse:
        """Admin submits filled planned DMP to Super Admin for final baseline approval."""
        if actor.role.name not in ("ADMIN_1", "SUPER_ADMIN"):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only Admin or Super Admin can submit the planned DMP for approval.",
            )

        stmt = (
            select(Project)
            .options(
                selectinload(Project.gates).selectinload(ProjectGate.activities),
            )
            .where(Project.id == project_id)
        )
        project = (await db.execute(stmt)).scalar_one_or_none()
        if not project:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found.")

        if project.dmp_plan_status == "APPROVED_BASELINE":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="DMP baseline plan is already approved and locked.",
            )

        # Ensure every applicable activity has planned start and end dates filled
        missing_dates = []
        for gate in sorted(project.gates, key=lambda g: g.gate_number):
            for act in gate.activities:
                if act.is_applicable and (not act.plan_start_date or not act.plan_end_date):
                    missing_dates.append(f"G{gate.gate_number} #{act.serial_no} ({act.activity_name})")

        if missing_dates:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={
                    "message": "Cannot submit DMP plan: all applicable activities must have Plan Start and Plan End dates.",
                    "missing_activities": missing_dates,
                },
            )

        now = datetime.now(timezone.utc)
        project.dmp_plan_status = "PENDING_PLAN_APPROVAL"
        project.dmp_plan_submitted_by_id = actor.id
        project.dmp_plan_submitted_at = now
        if remarks:
            project.dmp_plan_approval_remarks = remarks.strip()

        gate1 = next((g for g in project.gates if g.gate_number == 1), project.gates[0])
        db.add(
            GateTransitionLog(
                project_id=project.id,
                gate_id=gate1.id,
                actor_id=actor.id,
                action="PLAN_SUBMITTED",
                blocking_reasons=[{"remarks": remarks}] if remarks else [],
                ip_address=ip_address,
            )
        )
        await db.commit()
        return await cls.build_full_dmp_response(db, project_id)

    @classmethod
    async def approve_dmp_plan(
        cls,
        db: AsyncSession,
        project_id: uuid.UUID,
        approver: User,
        remarks: Optional[str],
        ip_address: str,
    ) -> ProjectDMPResponse:
        """
        Super Admin approves and locks the final planned DMP baseline (APPROVED_BASELINE).
        Also works directly if Super Admin fills the DMP themselves and finalizes it.
        """
        if approver.role.name != "SUPER_ADMIN":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only a Super Admin can approve and lock the final planned DMP baseline.",
            )

        stmt = (
            select(Project)
            .options(
                selectinload(Project.gates).selectinload(ProjectGate.activities),
                selectinload(Project.dmp_revisions),
            )
            .where(Project.id == project_id)
        )
        project = (await db.execute(stmt)).scalar_one_or_none()
        if not project:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found.")

        missing_dates = []
        for gate in sorted(project.gates, key=lambda g: g.gate_number):
            for act in gate.activities:
                if act.is_applicable and (not act.plan_start_date or not act.plan_end_date):
                    missing_dates.append(f"G{gate.gate_number} #{act.serial_no} ({act.activity_name})")

        if missing_dates:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={
                    "message": "All applicable DMP activities must have Plan Start and Plan End dates before baseline approval.",
                    "missing_activities": missing_dates,
                },
            )

        now = datetime.now(timezone.utc)
        if not project.dmp_plan_submitted_by_id:
            project.dmp_plan_submitted_by_id = approver.id
            project.dmp_plan_submitted_at = now

        project.dmp_plan_status = "APPROVED_BASELINE"
        project.dmp_plan_approved_by_id = approver.id
        project.dmp_plan_approved_at = now
        project.dmp_plan_approval_remarks = remarks.strip() if remarks else "Final Planned DMP Approved & Protected"

        # Update latest DMPRevision header block with Verified By / Approved By
        if project.dmp_revisions:
            latest_rev = project.dmp_revisions[0]
            if project.dmp_plan_submitted_by_id and not latest_rev.verified_by_id:
                latest_rev.verified_by_id = project.dmp_plan_submitted_by_id
            latest_rev.approved_by_id = approver.id

        gate1 = next((g for g in project.gates if g.gate_number == 1), project.gates[0])
        db.add(
            GateTransitionLog(
                project_id=project.id,
                gate_id=gate1.id,
                actor_id=approver.id,
                action="PLAN_APPROVED",
                blocking_reasons=[{"remarks": project.dmp_plan_approval_remarks}],
                ip_address=ip_address,
            )
        )
        await db.commit()
        return await cls.build_full_dmp_response(db, project_id)

    @classmethod
    async def build_full_dmp_response(
        cls, db: AsyncSession, project_id: uuid.UUID
    ) -> ProjectDMPResponse:
        """Assembles the complete Design Micro Plan (DMP) matrix for a project."""
        today = datetime.now(timezone.utc).date()
        stmt = (
            select(Project)
            .options(
                selectinload(Project.responsible_dsn),
                selectinload(Project.dmp_plan_submitted_by),
                selectinload(Project.dmp_plan_approved_by),
                selectinload(Project.gates)
                .selectinload(ProjectGate.activities)
                .selectinload(DMPActivity.owner),
                selectinload(Project.gates)
                .selectinload(ProjectGate.activities)
                .selectinload(DMPActivity.depends_on),
                selectinload(Project.gates).selectinload(ProjectGate.submitted_by),
                selectinload(Project.gates).selectinload(ProjectGate.admin1_approved_by),
                selectinload(Project.gates).selectinload(ProjectGate.admin2_approved_by),
                selectinload(Project.gates)
                .selectinload(ProjectGate.checklists)
                .selectinload(ProjectChecklist.responses)
                .selectinload(ChecklistResponse.observations),
                selectinload(Project.milestones),
                selectinload(Project.dmp_revisions).selectinload(DMPRevision.prepared_by),
                selectinload(Project.dmp_revisions).selectinload(DMPRevision.verified_by),
                selectinload(Project.dmp_revisions).selectinload(DMPRevision.approved_by),
            )
            .where(Project.id == project_id)
        )
        project = (await db.execute(stmt)).scalar_one()

        revisions_out = [cls.serialize_revision(r) for r in project.dmp_revisions]
        latest_revision = revisions_out[0] if revisions_out else None

        customer_ms = [
            cls.serialize_milestone(m)
            for m in project.milestones
            if m.track == "CUSTOMER_OTS"
        ]
        minda_ms = [
            cls.serialize_milestone(m)
            for m in project.milestones
            if m.track == "MINDA_INTERNAL"
        ]

        total_all_applicable = 0
        total_all_completed = 0

        gate_sections: List[DMPGateSectionOut] = []
        for gate in sorted(project.gates, key=lambda g: g.gate_number):
            sorted_acts = sorted(gate.activities, key=lambda a: a.serial_no)
            serialized_acts = [
                cls.serialize_activity(a, gate.gate_number, project) for a in sorted_acts
            ]
            applicable = [a for a in serialized_acts if a.is_applicable and a.status != "NA"]
            completed = [
                a for a in applicable if a.status in ("COMPLETED", "CLOSED_WITH_DELAY")
            ]
            delayed = [a for a in applicable if a.is_delayed or a.status == "DELAYED"]
            pct = (
                round((len(completed) / len(applicable)) * 100.0, 1)
                if applicable
                else 100.0
            )

            total_all_applicable += len(applicable)
            total_all_completed += len(completed)

            # Aggregate Checksheet Open / Closed / Overdue points for Concept 1 bottom summary cards
            g_open = 0
            g_closed = 0
            g_overdue = 0
            for chk in gate.checklists:
                for resp in chk.responses:
                    if resp.status == "NA":
                        continue
                    elif resp.status == "CLOSED":
                        g_closed += 1
                    else:
                        is_od = resp.status == "OVERDUE" or any(
                            o.status == "OVERDUE" or (o.status == "OPEN" and o.target_date < today)
                            for o in (resp.observations or [])
                        )
                        if is_od:
                            g_overdue += 1
                        else:
                            g_open += 1

            gate_sections.append(
                DMPGateSectionOut(
                    gate_id=gate.id,
                    gate_number=gate.gate_number,
                    gate_code=gate.gate_code,
                    gate_name=gate.gate_name,
                    status=gate.status,
                    rag_indicator=gate.rag_indicator,
                    submitted_by=UserRefOut.model_validate(gate.submitted_by)
                    if gate.submitted_by
                    else None,
                    submitted_for_approval_at=gate.submitted_for_approval_at,
                    admin1_approved_by=UserRefOut.model_validate(gate.admin1_approved_by)
                    if gate.admin1_approved_by
                    else None,
                    admin1_approved_at=gate.admin1_approved_at,
                    admin2_approved_by=UserRefOut.model_validate(gate.admin2_approved_by)
                    if gate.admin2_approved_by
                    else None,
                    admin2_approved_at=gate.admin2_approved_at,
                    total_applicable=len(applicable),
                    completed_count=len(completed),
                    delayed_count=len(delayed),
                    completion_percentage=pct,
                    open_points=g_open,
                    closed_points=g_closed,
                    overdue_points=g_overdue,
                    activities=serialized_acts,
                )
            )

        overall_pct = (
            round((total_all_completed / total_all_applicable) * 100.0, 1)
            if total_all_applicable
            else 0.0
        )

        return ProjectDMPResponse(
            project_id=project.id,
            project_code=project.project_code,
            customer_name=project.customer_name,
            model_name=project.model_name,
            customer_part_numbers=project.customer_part_numbers or [],
            customer_product_names=project.customer_product_names or [],
            minda_product_names=project.minda_product_names or [],
            plant_location=project.plant_location,
            responsible_dsn=UserRefOut.model_validate(project.responsible_dsn),
            dmp_plan_status=project.dmp_plan_status,
            dmp_plan_submitted_by=UserRefOut.model_validate(project.dmp_plan_submitted_by)
            if project.dmp_plan_submitted_by
            else None,
            dmp_plan_submitted_at=project.dmp_plan_submitted_at,
            dmp_plan_approved_by=UserRefOut.model_validate(project.dmp_plan_approved_by)
            if project.dmp_plan_approved_by
            else None,
            dmp_plan_approved_at=project.dmp_plan_approved_at,
            dmp_plan_approval_remarks=project.dmp_plan_approval_remarks,
            current_gate_number=project.current_gate_number,
            overall_progress_pct=overall_pct,
            latest_revision=latest_revision,
            revisions=revisions_out,
            customer_milestones=customer_ms,
            minda_milestones=minda_ms,
            gate_sections=gate_sections,
        )

    @classmethod
    async def create_revision_snapshot(
        cls,
        db: AsyncSession,
        project_id: uuid.UUID,
        prepared_by_id: uuid.UUID,
        revision_note: str,
        revision_date: Optional[date] = None,
        verified_by_id: Optional[uuid.UUID] = None,
        approved_by_id: Optional[uuid.UUID] = None,
    ) -> DMPRevisionOut:
        count_stmt = select(func.count(DMPRevision.id)).where(
            DMPRevision.project_id == project_id
        )
        existing_count = (await db.execute(count_stmt)).scalar_one()
        next_rev_num = f"{existing_count + 1:02d}"

        current_dmp = await cls.build_full_dmp_response(db, project_id)
        snapshot_payload = current_dmp.model_dump(
            mode="json",
            exclude={"revisions", "latest_revision"},
        )

        new_rev = DMPRevision(
            project_id=project_id,
            revision_number=next_rev_num,
            revision_note=revision_note.strip(),
            revision_date=revision_date or datetime.now(timezone.utc).date(),
            prepared_by_id=prepared_by_id,
            verified_by_id=verified_by_id,
            approved_by_id=approved_by_id,
            snapshot_data=snapshot_payload,
        )
        db.add(new_rev)
        await db.commit()

        loaded_rev = (
            await db.execute(
                select(DMPRevision)
                .options(
                    selectinload(DMPRevision.prepared_by),
                    selectinload(DMPRevision.verified_by),
                    selectinload(DMPRevision.approved_by),
                )
                .where(DMPRevision.id == new_rev.id)
            )
        ).scalar_one()
        return cls.serialize_revision(loaded_rev)
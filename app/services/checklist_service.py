import uuid
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.redis import redis_client
from app.models.apqp import (
    ChecklistResponse,
    DMPActivity,
    Observation,
    Project,
    ProjectChecklist,
    ProjectGate,
)
from app.schemas.apqp import UserRefOut
from app.schemas.checklists import (
    ChecklistResponseOut,
    ObservationBriefOut,
    ObservationOut,
    ProjectChecklistDetailResponse,
    ProjectChecklistSummaryOut,
)
from app.services.dmp_service import DMPService


class ChecklistService:
    """Manages SOP Checksheet states, DMP-timeline delay checks, Observation tickets, and live Project Rating/Grade roll-ups."""

    @staticmethod
    async def generate_ticket_number(db: AsyncSession) -> str:
        year = datetime.now(timezone.utc).year
        prefix = f"OBS-{year}-"
        count_stmt = select(func.count(Observation.id)).where(
            Observation.ticket_number.like(f"{prefix}%")
        )
        seq = (await db.execute(count_stmt)).scalar_one() + 1
        candidate = f"{prefix}{seq:04d}"

        while (
            await db.execute(
                select(Observation.id).where(Observation.ticket_number == candidate)
            )
        ).scalar_one_or_none():
            seq += 1
            candidate = f"{prefix}{seq:04d}"
        return candidate

    @staticmethod
    def compute_checklist_counts(checklist: ProjectChecklist) -> Dict[str, int]:
        today = datetime.now(timezone.utc).date()
        closed_count = 0
        open_count = 0
        overdue_count = 0
        na_count = 0

        for resp in checklist.responses:
            if resp.status == "NA":
                na_count += 1
            elif resp.status == "CLOSED":
                closed_count += 1
            else:
                has_overdue = resp.status == "OVERDUE" or any(
                    obs.status == "OVERDUE"
                    or (obs.status == "OPEN" and obs.target_date < today)
                    for obs in (resp.observations or [])
                )
                if has_overdue:
                    overdue_count += 1
                else:
                    open_count += 1

        return {
            "total_items": len(checklist.responses),
            "closed_count": closed_count,
            "open_count": open_count,
            "overdue_count": overdue_count,
            "na_count": na_count,
        }

    @classmethod
    async def recalculate_project_health(
        cls, db: AsyncSession, project_id: uuid.UUID, redis_conn=None,
    ) -> None:
        stmt = (
            select(Project)
            .options(
                selectinload(Project.checklists)
                .selectinload(ProjectChecklist.linked_dmp_activity),
                selectinload(Project.checklists)
                .selectinload(ProjectChecklist.responses)
                .selectinload(ChecklistResponse.observations),
                selectinload(Project.gates).selectinload(ProjectGate.activities),
            )
            .where(Project.id == project_id)
        )
        project = (await db.execute(stmt)).scalar_one()
        today = datetime.now(timezone.utc).date()

        total_closed = 0
        total_open = 0
        total_overdue = 0

        gate_has_overdue: Dict[uuid.UUID, bool] = {}
        gate_has_open_points: Dict[uuid.UUID, bool] = {}

        for chk in project.checklists:
            counts = cls.compute_checklist_counts(chk)
            total_closed += counts["closed_count"]
            total_open += counts["open_count"]
            total_overdue += counts["overdue_count"]

            if counts["overdue_count"] > 0:
                gate_has_overdue[chk.gate_id] = True
            if (counts["open_count"] + counts["overdue_count"]) > 0 and chk.status != "NA":
                gate_has_open_points[chk.gate_id] = True

            # Checksheet-vs-DMP Timeline Delay Rule
            dmp_deadline: date | None = None
            if chk.linked_dmp_activity and chk.linked_dmp_activity.plan_end_date:
                dmp_deadline = chk.linked_dmp_activity.plan_end_date
            else:
                gate_obj = next((g for g in project.gates if g.id == chk.gate_id), None)
                if gate_obj:
                    plan_ends = [
                        a.plan_end_date
                        for a in gate_obj.activities
                        if a.is_applicable and a.plan_end_date is not None
                    ]
                    if plan_ends:
                        dmp_deadline = max(plan_ends)

            effective_run_date = chk.review_date or (
                today if (counts["closed_count"] > 0 or counts["open_count"] > 0) else None
            )
            delayed_vs_dmp = bool(
                dmp_deadline and effective_run_date and effective_run_date > dmp_deadline
            )
            chk.is_delayed_vs_dmp = delayed_vs_dmp

            if chk.status not in ("POSTPONED", "NA"):
                if counts["total_items"] > 0 and counts["na_count"] == counts["total_items"]:
                    chk.status = "NA"
                elif counts["overdue_count"] > 0:
                    chk.status = "DELAYED"
                elif counts["open_count"] == 0 and counts["closed_count"] > 0:
                    chk.status = "CLOSED_WITH_DELAY" if delayed_vs_dmp else "ON_TIME"
                else:
                    chk.status = "DELAYED" if delayed_vs_dmp else "IN_PROGRESS"

        evaluated_points = total_closed + total_open + total_overdue
        if evaluated_points == 0:
            rating = Decimal("100.00")
        else:
            raw_pct = (Decimal(total_closed) / Decimal(evaluated_points)) * Decimal("100")
            rating = raw_pct.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        project.project_rating = rating

        if rating >= Decimal("95.00") and total_overdue == 0:
            project.project_grade = "A"
        elif rating >= Decimal("80.00"):
            project.project_grade = "B"
        elif rating >= Decimal("50.00"):
            project.project_grade = "C"
        else:
            project.project_grade = "D"

        any_gate_red = False
        for gate in project.gates:
            if gate.status in ("COMPLETED", "CLOSED_WITH_DELAY"):
                gate.rag_indicator = "GREEN"
                gate.has_open_points = False
                gate.is_gate_locked = False
                gate.lock_reason = None
                continue

            has_open = gate_has_open_points.get(gate.id, False)
            gate.has_open_points = has_open
            if gate.status != "LOCKED":
                gate.is_gate_locked = has_open
                gate.lock_reason = (
                    f"Gate {gate.gate_number} locked due to open checksheet/observation point(s)."
                    if has_open
                    else None
                )

            dmp_delayed = any(
                DMPService.compute_activity_metrics(act)[1] or act.status == "DELAYED"
                for act in gate.activities
            )
            if dmp_delayed or gate_has_overdue.get(gate.id, False):
                gate.rag_indicator = "RED"
                any_gate_red = True
            else:
                gate.rag_indicator = "YELLOW"

        if project.overall_status not in ("POSTPONED", "RELEASED"):
            if all(g.status in ("COMPLETED", "CLOSED_WITH_DELAY") for g in project.gates):
                project.overall_status = "RELEASED"
            elif any_gate_red or total_overdue > 0:
                project.overall_status = "DELAYED"
            else:
                project.overall_status = "IN_PROGRESS"

        target_redis = redis_conn or redis_client
        await target_redis.delete(
            "dashboard:matrix:ALL",
            f"dashboard:matrix:{project.plant_location.upper()}",
            "dashboard:eq:ALL:ALL",
            f"dashboard:eq:{project.plant_location.upper()}:ALL",
        )

    @classmethod
    def serialize_checklist_summary(
        cls, checklist: ProjectChecklist, gate_number: int
    ) -> ProjectChecklistSummaryOut:
        counts = cls.compute_checklist_counts(checklist)
        return ProjectChecklistSummaryOut(
            id=checklist.id,
            project_id=checklist.project_id,
            gate_id=checklist.gate_id,
            gate_number=gate_number,
            linked_dmp_activity_id=checklist.linked_dmp_activity_id,
            is_delayed_vs_dmp=checklist.is_delayed_vs_dmp,
            sop_code=checklist.sop_code,
            title=checklist.title,
            checkpoint_key=checklist.checkpoint_key,
            part_number_ref=checklist.part_number_ref,
            rev_no=checklist.rev_no,
            review_date=checklist.review_date,
            status=checklist.status,
            verified_by=UserRefOut.model_validate(checklist.verified_by)
            if getattr(checklist, "verified_by", None)
            else None,
            verified_at=checklist.verified_at,
            approved_by=UserRefOut.model_validate(checklist.approved_by)
            if getattr(checklist, "approved_by", None)
            else None,
            approved_at=checklist.approved_at,
            total_items=counts["total_items"],
            closed_count=counts["closed_count"],
            open_count=counts["open_count"],
            overdue_count=counts["overdue_count"],
            na_count=counts["na_count"],
            created_at=checklist.created_at,
        )

    @classmethod
    def serialize_checklist_detail(
        cls, checklist: ProjectChecklist, gate_number: int
    ) -> ProjectChecklistDetailResponse:
        summary = cls.serialize_checklist_summary(checklist, gate_number)
        responses_out = []

        for resp in sorted(checklist.responses, key=lambda r: r.sort_order):
            obs_briefs = [
                ObservationBriefOut(
                    id=obs.id,
                    ticket_number=obs.ticket_number,
                    status=obs.status,
                    issue_description=obs.issue_description,
                    target_date=obs.target_date,
                    assigned_to=UserRefOut.model_validate(obs.assigned_to),
                    evidence_url=obs.evidence_url,
                )
                for obs in sorted(resp.observations or [], key=lambda o: o.created_at)
            ]
            responses_out.append(
                ChecklistResponseOut(
                    id=resp.id,
                    checklist_id=resp.checklist_id,
                    item_code=resp.item_code,
                    sort_order=resp.sort_order,
                    question_text=resp.question_text,
                    status=resp.status,
                    mom_notes=resp.mom_notes,
                    reviewed_by=UserRefOut.model_validate(resp.reviewed_by)
                    if resp.reviewed_by
                    else None,
                    observations=obs_briefs,
                    updated_at=resp.updated_at,
                )
            )

        return ProjectChecklistDetailResponse(
            **summary.model_dump(),
            responses=responses_out,
        )

    @staticmethod
    def serialize_observation(
        obs: Observation,
        project: Project,
        gate_number: int,
        checklist: ProjectChecklist,
        response: ChecklistResponse,
    ) -> ObservationOut:
        today = datetime.now(timezone.utc).date()
        is_overdue = obs.status == "OVERDUE" or (
            obs.status == "OPEN" and obs.target_date < today
        )
        effective_status = "OVERDUE" if (obs.status == "OPEN" and is_overdue) else obs.status

        return ObservationOut(
            id=obs.id,
            ticket_number=obs.ticket_number,
            project_id=project.id,
            project_code=project.project_code,
            customer_name=project.customer_name,
            model_name=project.model_name,
            plant_location=project.plant_location,
            gate_id=obs.gate_id,
            gate_number=gate_number,
            checklist_id=checklist.id,
            sop_code=checklist.sop_code,
            response_id=response.id,
            item_code=response.item_code,
            question_text=response.question_text,
            issue_description=obs.issue_description,
            action_plan=obs.action_plan,
            assigned_to=UserRefOut.model_validate(obs.assigned_to),
            raised_by=UserRefOut.model_validate(obs.raised_by),
            target_date=obs.target_date,
            is_overdue=is_overdue,
            status=effective_status,
            evidence_url=obs.evidence_url,
            closure_remarks=obs.closure_remarks,
            verified_by=UserRefOut.model_validate(obs.verified_by)
            if obs.verified_by
            else None,
            closed_at=obs.closed_at,
            created_at=obs.created_at,
            updated_at=obs.updated_at,
        )
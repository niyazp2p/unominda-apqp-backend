import uuid
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.apqp import (
    ChecklistResponse,
    GateTransitionLog,
    Project,
    ProjectChecklist,
    ProjectGate,
)
from app.models.identity import User
from app.schemas.apqp import UserRefOut
from app.schemas.gate_dashboard import (
    GateApprovalActionResponse,
    GateBlockingReasonOut,
    GateReadinessResponse,
)
from app.services.checklist_service import ChecklistService


class GateTransitionManager:
    """
    Core Uno Minda Compliance & System Lock Engine.
    Enforces:
      1. Approved DMP Baseline Plan before gate advancement
      2. Sequential Gate order (Gate N-1 completed)
      3. 100% completion of applicable DMP activities for Gate N
      4. Zero Open or Overdue checksheet items / observations
      5. Upline / Dual Admin digital sign-offs to unlock Gate N+1
    """

    @staticmethod
    async def submit_gate_for_approval(
        db: AsyncSession,
        project_id: uuid.UUID,
        gate_number: int,
        actor: User,
        remarks: Optional[str],
        ip_address: str,
    ) -> tuple[GateReadinessResponse, Optional[User]]:
        """
        Req #5: Assigned project engineer submits a fully executed Gate to their
        upline manager / Admin approvers for verification and next-gate unlock.
        """
        stmt = (
            select(Project)
            .options(
                selectinload(Project.responsible_dsn).selectinload(User.upline_manager),
                selectinload(Project.gates).selectinload(ProjectGate.activities),
            )
            .where(Project.id == project_id)
        )
        project = (await db.execute(stmt)).scalar_one_or_none()
        if not project:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found.")

        if project.dmp_plan_status != "APPROVED_BASELINE":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Cannot submit gate: DMP baseline plan has not been approved yet.",
            )

        if (
            actor.role.name not in ("SUPER_ADMIN", "ADMIN_1")
            and project.responsible_dsn_id != actor.id
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only the assigned project engineer can submit this gate for upline approval.",
            )

        gate = next((g for g in project.gates if g.gate_number == gate_number), None)
        if not gate:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Gate not found.")

        if gate.status == "LOCKED":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Gate {gate_number} is currently LOCKED until Gate {gate_number - 1} is approved.",
            )

        if gate.status in ("COMPLETED", "CLOSED_WITH_DELAY"):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Gate {gate_number} is already approved and completed.",
            )

        readiness = await GateTransitionManager.evaluate_gate_readiness(
            db, project_id, gate_number
        )
        if not readiness.dmp_ready:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={
                    "message": f"Complete 100% of Gate {gate_number} DMP activities before submitting to upline.",
                    "blocking_reasons": [
                        b.model_dump()
                        for b in readiness.blocking_reasons
                        if b.rule == "DMP_INCOMPLETE"
                    ],
                },
            )

        gate.status = "PENDING_APPROVAL"
        gate.submitted_by_id = actor.id
        gate.submitted_for_approval_at = datetime.now(timezone.utc)

        db.add(
            GateTransitionLog(
                project_id=project.id,
                gate_id=gate.id,
                actor_id=actor.id,
                action="GATE_SUBMITTED",
                blocking_reasons=[{"remarks": remarks}] if remarks else [],
                ip_address=ip_address,
            )
        )
        await db.commit()

        updated_readiness = await GateTransitionManager.evaluate_gate_readiness(
            db, project_id, gate_number
        )
        upline = project.responsible_dsn.upline_manager if project.responsible_dsn else None
        return updated_readiness, upline

    @staticmethod
    async def evaluate_gate_readiness(
        db: AsyncSession,
        project_id: uuid.UUID,
        gate_number: int,
    ) -> GateReadinessResponse:
        project_stmt = (
            select(Project)
            .options(
                selectinload(Project.gates).selectinload(ProjectGate.activities),
                selectinload(Project.gates).selectinload(ProjectGate.admin1_approved_by),
                selectinload(Project.gates).selectinload(ProjectGate.admin2_approved_by),
                selectinload(Project.gates)
                .selectinload(ProjectGate.checklists)
                .selectinload(ProjectChecklist.responses)
                .selectinload(ChecklistResponse.observations),
            )
            .where(Project.id == project_id)
        )
        project = (await db.execute(project_stmt)).scalar_one_or_none()
        if not project:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Project not found."
            )

        gates_by_num = {g.gate_number: g for g in project.gates}
        gate = gates_by_num.get(gate_number)
        if not gate:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Gate {gate_number} not found for this project.",
            )

        blocking_reasons: List[GateBlockingReasonOut] = []
        today = datetime.now(timezone.utc).date()

        if project.dmp_plan_status != "APPROVED_BASELINE":
            blocking_reasons.append(
                GateBlockingReasonOut(
                    rule="DMP_BASELINE_NOT_APPROVED",
                    message="Planned DMP baseline must be approved by Super Admin before gate release.",
                    reference_code="DMP_PLAN",
                )
            )

        # 1. Sequential Gate Order Check
        previous_gate_completed = True
        if gate_number > 1:
            prev_gate = gates_by_num.get(gate_number - 1)
            if not prev_gate or prev_gate.status not in ("COMPLETED", "CLOSED_WITH_DELAY"):
                previous_gate_completed = False
                blocking_reasons.append(
                    GateBlockingReasonOut(
                        rule="PREVIOUS_GATE_LOCKED",
                        message=f"Gate {gate_number - 1} ({prev_gate.gate_name if prev_gate else 'Prior Gate'}) must be completed before Gate {gate_number} can be approved.",
                        reference_code=f"G{gate_number - 1}",
                    )
                )

        # 2. 100% Applicable DMP Activity Completion Check
        applicable_acts = [
            a for a in gate.activities if a.is_applicable and a.status != "NA"
        ]
        completed_acts = [
            a
            for a in applicable_acts
            if a.status in ("COMPLETED", "CLOSED_WITH_DELAY") and a.actual_end_date is not None
        ]
        incomplete_acts = [
            a
            for a in applicable_acts
            if a.status not in ("COMPLETED", "CLOSED_WITH_DELAY") or a.actual_end_date is None
        ]

        for act in incomplete_acts:
            blocking_reasons.append(
                GateBlockingReasonOut(
                    rule="DMP_INCOMPLETE",
                    message=f"DMP Activity #{act.serial_no} '{act.activity_name}' is currently '{act.status}'.",
                    reference_id=str(act.id),
                    reference_code=act.apqp_sno or f"ACT-{act.serial_no}",
                )
            )

        dmp_pct = (
            round((len(completed_acts) / len(applicable_acts)) * 100.0, 1)
            if applicable_acts
            else 100.0
        )
        dmp_ready = len(incomplete_acts) == 0

        # 3. Zero Open / Overdue Checksheet Items & Observation Tickets Check
        open_chk_items = 0
        overdue_chk_items = 0
        open_obs_count = 0
        overdue_obs_count = 0
        seen_obs_ids = set()

        for chk in gate.checklists:
            if chk.status == "NA":
                continue
            for resp in chk.responses:
                if resp.status in ("CLOSED", "NA"):
                    continue
                is_item_overdue = resp.status == "OVERDUE" or any(
                    o.status == "OVERDUE" or (o.status == "OPEN" and o.target_date < today)
                    for o in (resp.observations or [])
                )
                if is_item_overdue:
                    overdue_chk_items += 1
                else:
                    open_chk_items += 1

                blocking_reasons.append(
                    GateBlockingReasonOut(
                        rule="CHECKSHEET_ITEM_UNCLOSED",
                        message=f"{chk.sop_code} Item #{resp.item_code} is '{'OVERDUE' if is_item_overdue else resp.status}'.",
                        reference_id=str(resp.id),
                        reference_code=f"{chk.sop_code}#{resp.item_code}",
                    )
                )

                for obs in resp.observations or []:
                    if obs.id in seen_obs_ids or obs.status == "CLOSED":
                        continue
                    seen_obs_ids.add(obs.id)
                    if obs.status == "OVERDUE" or obs.target_date < today:
                        overdue_obs_count += 1
                    else:
                        open_obs_count += 1
                    blocking_reasons.append(
                        GateBlockingReasonOut(
                            rule="OPEN_OBSERVATION_TICKET",
                            message=f"Observation {obs.ticket_number} (due {obs.target_date.isoformat()}) is still '{obs.status}'.",
                            reference_id=str(obs.id),
                            reference_code=obs.ticket_number,
                        )
                    )

        checklists_ready = (
            open_chk_items == 0
            and overdue_chk_items == 0
            and open_obs_count == 0
            and overdue_obs_count == 0
        )

        # 4. Dual Administrative / Upline Signatures
        admin1_signed = gate.admin1_approved_by_id is not None
        admin2_signed = gate.admin2_approved_by_id is not None

        if not admin1_signed:
            blocking_reasons.append(
                GateBlockingReasonOut(
                    rule="MISSING_ADMIN1_SIGNOFF",
                    message="Primary verifier (Admin 1 / Upline Manager) digital signature is pending.",
                    reference_code="ADMIN_1",
                )
            )
        if not admin2_signed:
            blocking_reasons.append(
                GateBlockingReasonOut(
                    rule="MISSING_ADMIN2_SIGNOFF",
                    message="Final approver (Admin 2 / Super Admin) digital signature is pending.",
                    reference_code="ADMIN_2",
                )
            )

        technical_ready = (
            project.dmp_plan_status == "APPROVED_BASELINE"
            and previous_gate_completed
            and dmp_ready
            and checklists_ready
        )
        ready_for_admin1 = technical_ready and not admin1_signed
        ready_for_admin2 = technical_ready and not admin2_signed
        can_unlock_next_gate = technical_ready and admin1_signed and admin2_signed

        return GateReadinessResponse(
            project_id=project.id,
            project_code=project.project_code,
            gate_id=gate.id,
            gate_number=gate.gate_number,
            gate_code=gate.gate_code,
            gate_name=gate.gate_name,
            status=gate.status,
            rag_indicator=gate.rag_indicator,
            previous_gate_completed=previous_gate_completed,
            total_applicable_activities=len(applicable_acts),
            completed_activities=len(completed_acts),
            dmp_completion_percentage=dmp_pct,
            dmp_ready=dmp_ready,
            open_checklist_items=open_chk_items,
            overdue_checklist_items=overdue_chk_items,
            open_observations_count=open_obs_count,
            overdue_observations_count=overdue_obs_count,
            checklists_ready=checklists_ready,
            admin1_signed=admin1_signed,
            admin1_approved_by=UserRefOut.model_validate(gate.admin1_approved_by)
            if gate.admin1_approved_by
            else None,
            admin1_approved_at=gate.admin1_approved_at,
            admin1_remarks=gate.admin1_remarks,
            admin2_signed=admin2_signed,
            admin2_approved_by=UserRefOut.model_validate(gate.admin2_approved_by)
            if gate.admin2_approved_by
            else None,
            admin2_approved_at=gate.admin2_approved_at,
            admin2_remarks=gate.admin2_remarks,
            ready_for_admin1=ready_for_admin1,
            ready_for_admin2=ready_for_admin2,
            can_unlock_next_gate=can_unlock_next_gate,
            blocking_reasons=blocking_reasons,
        )

    @classmethod
    async def apply_admin_approval(
        cls,
        db: AsyncSession,
        project_id: uuid.UUID,
        gate_number: int,
        approver: User,
        approval_slot: str,  # "ADMIN_1" | "ADMIN_2"
        remarks: Optional[str],
        ip_address: str,
    ) -> GateApprovalActionResponse:
        """
        Executes atomic row-locked Gate approval by upline / Admin 1 & Admin 2.
        Automatically unlocks Gate N+1 once both signatures and all quality checks pass.
        """
        lock_stmt = (
            select(ProjectGate)
            .where(
                ProjectGate.project_id == project_id,
                ProjectGate.gate_number == gate_number,
            )
            .with_for_update(of=ProjectGate.__table__)
        )
        locked_gate = (await db.execute(lock_stmt)).scalar_one_or_none()
        if not locked_gate:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Gate {gate_number} not found.",
            )

        if locked_gate.status in ("COMPLETED", "CLOSED_WITH_DELAY"):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Gate {gate_number} ({locked_gate.gate_name}) is already completed and locked.",
            )

        readiness = await cls.evaluate_gate_readiness(db, project_id, gate_number)

        technical_blockers = [
            b
            for b in readiness.blocking_reasons
            if b.rule not in ("MISSING_ADMIN1_SIGNOFF", "MISSING_ADMIN2_SIGNOFF")
        ]
        if technical_blockers:
            db.add(
                GateTransitionLog(
                    project_id=project_id,
                    gate_id=locked_gate.id,
                    actor_id=approver.id,
                    action="TRANSITION_BLOCKED",
                    blocking_reasons=[b.model_dump() for b in technical_blockers],
                    ip_address=ip_address,
                )
            )
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "message": f"Gate {gate_number} ({locked_gate.gate_name}) transition blocked by System Lock.",
                    "blocking_reasons": [b.model_dump() for b in technical_blockers],
                },
            )

        now = datetime.now(timezone.utc)

        if approval_slot == "ADMIN_1":
            if locked_gate.admin1_approved_by_id is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Admin 1 / Upline signature has already been recorded for this gate.",
                )
            if (
                locked_gate.admin2_approved_by_id == approver.id
                and approver.role.name != "SUPER_ADMIN"
            ):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Segregation of duties violation: Admin 1 and Admin 2 approvers must be distinct users.",
                )
            locked_gate.admin1_approved_by_id = approver.id
            locked_gate.admin1_approved_at = now
            locked_gate.admin1_remarks = remarks.strip() if remarks else None
            log_action = "ADMIN1_SIGNED"

        elif approval_slot == "ADMIN_2":
            if locked_gate.admin2_approved_by_id is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Admin 2 signature has already been recorded for this gate.",
                )
            if (
                locked_gate.admin1_approved_by_id == approver.id
                and approver.role.name != "SUPER_ADMIN"
            ):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Segregation of duties violation: Admin 1 and Admin 2 approvers must be distinct users.",
                )
            locked_gate.admin2_approved_by_id = approver.id
            locked_gate.admin2_approved_at = now
            locked_gate.admin2_remarks = remarks.strip() if remarks else None
            log_action = "ADMIN2_SIGNED"
        else:
            raise ValueError(f"Invalid approval_slot: {approval_slot}")

        db.add(
            GateTransitionLog(
                project_id=project_id,
                gate_id=locked_gate.id,
                actor_id=approver.id,
                action=log_action,
                blocking_reasons=[],
                ip_address=ip_address,
            )
        )

        next_gate_unlocked: Optional[int] = None
        project = (
            await db.execute(
                select(Project)
                .options(
                    selectinload(Project.gates),
                    selectinload(Project.gates).selectinload(ProjectGate.activities),
                )
                .where(Project.id == project_id)
            )
        ).scalar_one()

        if (
            locked_gate.admin1_approved_by_id is not None
            and locked_gate.admin2_approved_by_id is not None
        ):
            had_delayed_activity = any(
                a.status == "CLOSED_WITH_DELAY"
                for a in locked_gate.activities
                if a.is_applicable
            )
            locked_gate.status = (
                "CLOSED_WITH_DELAY" if had_delayed_activity else "COMPLETED"
            )
            locked_gate.rag_indicator = "GREEN"
            locked_gate.completed_at = now

            if gate_number < 4:
                next_gate = next(
                    (g for g in project.gates if g.gate_number == gate_number + 1),
                    None,
                )
                if next_gate and next_gate.status == "LOCKED":
                    next_gate.status = "IN_PROGRESS"
                    next_gate.unlocked_at = now
                    project.current_gate_number = next_gate.gate_number
                    next_gate_unlocked = next_gate.gate_number

                    db.add(
                        GateTransitionLog(
                            project_id=project_id,
                            gate_id=next_gate.id,
                            actor_id=approver.id,
                            action="GATE_UNLOCKED",
                            blocking_reasons=[],
                            ip_address=ip_address,
                        )
                    )
            else:
                project.overall_status = "RELEASED"

            message = (
                f"Gate {gate_number} ({locked_gate.gate_name}) fully approved and closed."
                + (
                    f" Gate {next_gate_unlocked} is now UNLOCKED."
                    if next_gate_unlocked
                    else " All 4 APQP Gates are complete; project is RELEASED."
                )
            )
        else:
            locked_gate.status = "PENDING_APPROVAL"
            pending_slot = (
                "Admin 2" if locked_gate.admin1_approved_by_id else "Admin 1"
            )
            message = f"{approval_slot} signature recorded. Awaiting {pending_slot} signature to unlock next gate."

        await db.flush()
        await ChecklistService.recalculate_project_health(db, project_id)
        await db.commit()

        updated_readiness = await cls.evaluate_gate_readiness(
            db, project_id, gate_number
        )
        return GateApprovalActionResponse(
            message=message,
            gate_number=gate_number,
            gate_name=locked_gate.gate_name,
            new_gate_status=locked_gate.status,
            next_gate_unlocked=next_gate_unlocked,
            project_current_gate=project.current_gate_number,
            readiness=updated_readiness,
        )

    @classmethod
    async def revoke_pending_approval(
        cls,
        db: AsyncSession,
        project_id: uuid.UUID,
        gate_number: int,
        actor: User,
        target_role: str,
        reason: str,
        ip_address: str,
    ) -> GateReadinessResponse:
        lock_stmt = (
            select(ProjectGate)
            .where(
                ProjectGate.project_id == project_id,
                ProjectGate.gate_number == gate_number,
            )
            .with_for_update(of=ProjectGate.__table__)
        )
        gate = (await db.execute(lock_stmt)).scalar_one_or_none()
        if not gate:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Gate not found."
            )

        if gate.status in ("COMPLETED", "CLOSED_WITH_DELAY"):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Cannot revoke signatures on an already completed gate.",
            )

        normalized_target = target_role.strip().upper()
        if normalized_target in ("ADMIN_1", "ALL"):
            gate.admin1_approved_by_id = None
            gate.admin1_approved_at = None
            gate.admin1_remarks = None
        if normalized_target in ("ADMIN_2", "ALL"):
            gate.admin2_approved_by_id = None
            gate.admin2_approved_at = None
            gate.admin2_remarks = None

        if gate.admin1_approved_by_id is None and gate.admin2_approved_by_id is None:
            gate.status = "IN_PROGRESS"

        db.add(
            GateTransitionLog(
                project_id=project_id,
                gate_id=gate.id,
                actor_id=actor.id,
                action="APPROVAL_REVOKED",
                blocking_reasons=[{"target_role": normalized_target, "reason": reason}],
                ip_address=ip_address,
            )
        )
        await db.commit()
        return await cls.evaluate_gate_readiness(db, project_id, gate_number)
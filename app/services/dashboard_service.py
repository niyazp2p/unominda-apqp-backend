import json
import uuid
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import List, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.redis import redis_client
from app.models.apqp import (
    ChecklistResponse,
    DMPActivity,
    Project,
    ProjectChecklist,
    ProjectGate,
)
from app.schemas.gate_dashboard import (
    CheckpointMatrixCellOut,
    EQActivityStatusSummaryOut,
    EQCustomerMixItemOut,
    EQCustomerPerformanceOut,
    EQPersonPerformanceOut,
    EQProjectPerformanceOut,
    EQReflectionResponse,
    MasterMatrixKPIsOut,
    MasterMatrixResponse,
    MasterMatrixRowOut,
)
from app.services.checklist_service import ChecklistService

CACHE_TTL_SECONDS = 300


class DashboardService:
    """Builds and caches the Uno Minda Master Matrix Dashboard and EQ Reflection Analytics."""

    @classmethod
    async def get_master_matrix(
        cls,
        db: AsyncSession,
        plant_scope: str,
        bypass_cache: bool = False,
    ) -> MasterMatrixResponse:
        normalized_scope = plant_scope.strip().upper()
        cache_key = f"dashboard:matrix:{normalized_scope}"

        if not bypass_cache:
            cached_raw = await redis_client.get(cache_key)
            if cached_raw:
                payload = json.loads(cached_raw)
                payload["cached"] = True
                return MasterMatrixResponse.model_validate(payload)

        stmt = (
            select(Project)
            .options(
                selectinload(Project.responsible_dsn),
                selectinload(Project.gates),
                selectinload(Project.checklists).selectinload(ProjectChecklist.gate),
                selectinload(Project.checklists)
                .selectinload(ProjectChecklist.responses)
                .selectinload(ChecklistResponse.observations),
            )
            .order_by(Project.created_at.asc())
        )
        if normalized_scope != "ALL":
            stmt = stmt.where(Project.plant_location == normalized_scope)

        projects = (await db.execute(stmt)).scalars().all()

        rows: List[MasterMatrixRowOut] = []
        rag_green = 0
        rag_yellow = 0
        rag_red = 0
        grade_counts = {"A": 0, "B": 0, "C": 0, "D": 0}
        portfolio_open_obs = 0
        portfolio_overdue_obs = 0
        rating_sum = Decimal("0.00")

        for idx, proj in enumerate(projects, start=1):
            sorted_checklists = sorted(
                proj.checklists,
                key=lambda c: (c.gate.gate_number, c.sop_code),
            )

            checkpoint_cells: List[CheckpointMatrixCellOut] = []
            on_time_cnt = 0
            in_progress_cnt = 0
            delayed_cnt = 0
            postponed_cnt = 0
            closed_delay_cnt = 0

            proj_open_pts = 0
            proj_closed_pts = 0
            proj_overdue_pts = 0

            for chk in sorted_checklists:
                counts = ChecklistService.compute_checklist_counts(chk)
                proj_open_pts += counts["open_count"]
                proj_closed_pts += counts["closed_count"]
                proj_overdue_pts += counts["overdue_count"]

                if chk.status == "ON_TIME":
                    on_time_cnt += 1
                elif chk.status == "IN_PROGRESS":
                    in_progress_cnt += 1
                elif chk.status == "DELAYED":
                    delayed_cnt += 1
                elif chk.status == "POSTPONED":
                    postponed_cnt += 1
                elif chk.status == "CLOSED_WITH_DELAY":
                    closed_delay_cnt += 1

                checkpoint_cells.append(
                    CheckpointMatrixCellOut(
                        checkpoint_key=chk.checkpoint_key,
                        sop_code=chk.sop_code,
                        title=chk.title,
                        gate_number=chk.gate.gate_number,
                        status=chk.status,
                        open_points=counts["open_count"],
                        closed_points=counts["closed_count"],
                        overdue_points=counts["overdue_count"],
                    )
                )

            gate_statuses = {
                f"G{g.gate_number}": g.status
                for g in sorted(proj.gates, key=lambda x: x.gate_number)
            }

            if proj.overall_status == "RELEASED" or all(
                g.status in ("COMPLETED", "CLOSED_WITH_DELAY") for g in proj.gates
            ):
                rag_status = "GREEN"
                rag_green += 1
            elif (
                proj.overall_status == "DELAYED"
                or proj_overdue_pts > 0
                or delayed_cnt > 0
                or any(g.rag_indicator == "RED" for g in proj.gates)
            ):
                rag_status = "RED"
                rag_red += 1
            else:
                rag_status = "YELLOW"
                rag_yellow += 1

            grade_key = proj.project_grade if proj.project_grade in grade_counts else "D"
            grade_counts[grade_key] += 1
            portfolio_open_obs += proj_open_pts
            portfolio_overdue_obs += proj_overdue_pts
            rating_sum += proj.project_rating

            total_pts = proj_open_pts + proj_closed_pts + proj_overdue_pts
            rows.append(
                MasterMatrixRowOut(
                    serial_no=idx,
                    project_id=proj.id,
                    project_code=proj.project_code,
                    development_type=proj.development_type,
                    customer_name=proj.customer_name,
                    model_name=proj.model_name,
                    customer_part_numbers=proj.customer_part_numbers or [],
                    umkl_code=proj.umkl_code,
                    mds_release_status=proj.mds_release_status,
                    mds_release_date=proj.mds_release_date,
                    microplan_release_date=proj.microplan_release_date,
                    responsible_dsn_name=proj.responsible_dsn.full_name,
                    minda_product_names=proj.minda_product_names or [],
                    plant_location=proj.plant_location,
                    current_gate_number=proj.current_gate_number,
                    current_gate_label=f"Gate-{proj.current_gate_number}",
                    category=proj.category,
                    checkpoints=checkpoint_cells,
                    gate_statuses=gate_statuses,
                    on_time_count=on_time_cnt,
                    in_progress_count=in_progress_cnt,
                    delayed_count=delayed_cnt,
                    postponed_count=postponed_cnt,
                    closed_with_delay_count=closed_delay_cnt,
                    total_open_points=proj_open_pts,
                    total_closed_points=proj_closed_pts,
                    total_overdue_points=proj_overdue_pts,
                    total_points=total_pts,
                    project_rating=proj.project_rating,
                    project_grade=proj.project_grade,
                    rag_status=rag_status,
                )
            )

        avg_rating = (
            (rating_sum / Decimal(len(projects))).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            if projects
            else Decimal("100.00")
        )

        response = MasterMatrixResponse(
            plant_scope=normalized_scope,
            generated_at=datetime.now(timezone.utc),
            cached=False,
            kpis=MasterMatrixKPIsOut(
                total_projects=len(projects),
                rag_complete_green=rag_green,
                rag_in_progress_yellow=rag_yellow,
                rag_open_issue_red=rag_red,
                grade_a_count=grade_counts["A"],
                grade_b_count=grade_counts["B"],
                grade_c_count=grade_counts["C"],
                grade_d_count=grade_counts["D"],
                total_open_observations=portfolio_open_obs,
                total_overdue_observations=portfolio_overdue_obs,
                average_project_rating=avg_rating,
            ),
            rows=rows,
        )

        await redis_client.setex(
            cache_key, CACHE_TTL_SECONDS, response.model_dump_json()
        )
        return response

    @classmethod
    async def get_eq_reflection(
        cls,
        db: AsyncSession,
        plant_scope: str,
        customer_filter: Optional[str] = None,
        bypass_cache: bool = False,
    ) -> EQReflectionResponse:
        normalized_scope = plant_scope.strip().upper()
        cust_key = customer_filter.strip().upper() if customer_filter else "ALL"
        cache_key = f"dashboard:eq:{normalized_scope}:{cust_key}"

        if not bypass_cache:
            cached_raw = await redis_client.get(cache_key)
            if cached_raw:
                payload = json.loads(cached_raw)
                payload["cached"] = True
                return EQReflectionResponse.model_validate(payload)

        today = datetime.now(timezone.utc).date()
        stmt = (
            select(Project)
            .options(
                selectinload(Project.responsible_dsn),
                selectinload(Project.gates)
                .selectinload(ProjectGate.activities)
                .selectinload(DMPActivity.owner),
                selectinload(Project.checklists)
                .selectinload(ProjectChecklist.responses)
                .selectinload(ChecklistResponse.observations),
            )
            .order_by(Project.created_at.asc())
        )
        if normalized_scope != "ALL":
            stmt = stmt.where(Project.plant_location == normalized_scope)
        if cust_key != "ALL":
            stmt = stmt.where(func.upper(Project.customer_name) == cust_key)

        projects = (await db.execute(stmt)).scalars().all()

        customer_counts: dict[str, int] = {}
        cust_perf_acc: dict[str, dict] = {}
        person_perf_acc: dict[uuid.UUID, dict] = {}
        project_perf_rows: List[EQProjectPerformanceOut] = []

        tot_acts = 0
        tot_on_time = 0
        tot_in_prog = 0
        tot_delayed = 0
        tot_closed_delay = 0
        tot_postponed = 0
        tot_chk_delayed_vs_dmp = 0

        for proj in projects:
            cust_label = proj.customer_name.strip().upper()
            customer_counts[cust_label] = customer_counts.get(cust_label, 0) + 1
            c_bucket = cust_perf_acc.setdefault(
                cust_label,
                {
                    "total_projects": 0,
                    "on_time": 0,
                    "delayed": 0,
                    "open_points": 0,
                    "rating_sum": Decimal("0.00"),
                },
            )
            c_bucket["total_projects"] += 1
            c_bucket["rating_sum"] += proj.project_rating

            p_planned = 0
            p_on_time = 0
            p_closed_delay = 0
            p_overdue = 0

            for gate in proj.gates:
                for act in gate.activities:
                    if not act.is_applicable or act.status == "NA":
                        continue
                    p_planned += 1
                    tot_acts += 1

                    is_act_overdue = act.status == "DELAYED" or (
                        act.status not in ("COMPLETED", "CLOSED_WITH_DELAY", "POSTPONED")
                        and act.plan_end_date is not None
                        and act.plan_end_date < today
                    )

                    if act.status == "COMPLETED":
                        p_on_time += 1
                        tot_on_time += 1
                        c_bucket["on_time"] += 1
                    elif act.status == "CLOSED_WITH_DELAY":
                        p_closed_delay += 1
                        tot_closed_delay += 1
                        c_bucket["delayed"] += 1
                    elif act.status == "POSTPONED":
                        tot_postponed += 1
                    elif is_act_overdue:
                        p_overdue += 1
                        tot_delayed += 1
                        c_bucket["delayed"] += 1
                    else:
                        tot_in_prog += 1

                    owner = act.owner or proj.responsible_dsn
                    if owner:
                        p_acc = person_perf_acc.setdefault(
                            owner.id,
                            {
                                "user": owner,
                                "assigned": 0,
                                "on_time": 0,
                                "closed_delay": 0,
                                "overdue": 0,
                                "open_obs": 0,
                            },
                        )
                        p_acc["assigned"] += 1
                        if act.status == "COMPLETED":
                            p_acc["on_time"] += 1
                        elif act.status == "CLOSED_WITH_DELAY":
                            p_acc["closed_delay"] += 1
                        elif is_act_overdue:
                            p_acc["overdue"] += 1

            p_chk_delayed = sum(1 for c in proj.checklists if c.is_delayed_vs_dmp)
            tot_chk_delayed_vs_dmp += p_chk_delayed

            p_open_pts = 0
            for chk in proj.checklists:
                counts = ChecklistService.compute_checklist_counts(chk)
                p_open_pts += counts["open_count"] + counts["overdue_count"]
                for resp in chk.responses:
                    for obs in resp.observations or []:
                        if obs.status != "CLOSED" and obs.assigned_to_id in person_perf_acc:
                            person_perf_acc[obs.assigned_to_id]["open_obs"] += 1

            c_bucket["open_points"] += p_open_pts

            project_perf_rows.append(
                EQProjectPerformanceOut(
                    project_id=proj.id,
                    project_code=proj.project_code,
                    customer_name=proj.customer_name,
                    model_name=proj.model_name,
                    plant_location=proj.plant_location,
                    current_gate_number=proj.current_gate_number,
                    planned_activities=p_planned,
                    on_time_completed=p_on_time,
                    closed_with_delay=p_closed_delay,
                    overdue_activities=p_overdue,
                    delayed_checksheets_vs_dmp=p_chk_delayed,
                    project_rating=proj.project_rating,
                    project_grade=proj.project_grade,
                )
            )

        customer_mix = [
            EQCustomerMixItemOut(customer_name=k, project_count=v)
            for k, v in sorted(customer_counts.items(), key=lambda x: (-x[1], x[0]))
        ]

        customer_perf = [
            EQCustomerPerformanceOut(
                customer_name=k,
                total_projects=v["total_projects"],
                on_time_activities=v["on_time"],
                delayed_activities=v["delayed"],
                open_points=v["open_points"],
                average_rating=(v["rating_sum"] / Decimal(v["total_projects"])).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                ),
            )
            for k, v in sorted(cust_perf_acc.items(), key=lambda x: x[0])
        ]

        person_perf: List[EQPersonPerformanceOut] = []
        for uid, v in person_perf_acc.items():
            u = v["user"]
            assigned = v["assigned"]
            adherence = (
                round((v["on_time"] / assigned) * 100.0, 1) if assigned > 0 else 100.0
            )
            person_perf.append(
                EQPersonPerformanceOut(
                    user_id=uid,
                    employee_id=u.employee_id,
                    full_name=u.full_name,
                    department=u.department,
                    plant_location=u.plant_location,
                    assigned_activities=assigned,
                    on_time_completed=v["on_time"],
                    closed_with_delay=v["closed_delay"],
                    overdue_activities=v["overdue"],
                    open_observations=v["open_obs"],
                    adherence_pct=adherence,
                )
            )
        person_perf.sort(key=lambda x: (-x.adherence_pct, x.full_name))

        response = EQReflectionResponse(
            plant_scope=normalized_scope,
            generated_at=datetime.now(timezone.utc),
            cached=False,
            total_projects=len(projects),
            customer_wise_projects=customer_mix,
            activity_status=EQActivityStatusSummaryOut(
                total_activities=tot_acts,
                on_time_completed=tot_on_time,
                in_progress=tot_in_prog,
                delayed=tot_delayed,
                closed_with_delay=tot_closed_delay,
                postponed=tot_postponed,
                checksheets_delayed_vs_dmp=tot_chk_delayed_vs_dmp,
            ),
            customer_performance=customer_perf,
            project_performance=project_perf_rows,
            person_performance=person_perf,
        )

        await redis_client.setex(cache_key, CACHE_TTL_SECONDS, response.model_dump_json())
        return response
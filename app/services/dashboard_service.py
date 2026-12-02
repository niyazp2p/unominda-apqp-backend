import json
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.redis import redis_client
from app.models.apqp import (
    ChecklistResponse,
    Project,
    ProjectChecklist,
    ProjectGate,
)
from app.schemas.gate_dashboard import (
    CheckpointMatrixCellOut,
    MasterMatrixKPIsOut,
    MasterMatrixResponse,
    MasterMatrixRowOut,
)
from app.services.checklist_service import ChecklistService

CACHE_TTL_SECONDS = 300


class DashboardService:
    """Builds and caches the Uno Minda Master Matrix Dashboard."""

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

            # Executive RAG classification: GREEN (Complete), YELLOW (In Progress), RED (Open Issue / Delayed)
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
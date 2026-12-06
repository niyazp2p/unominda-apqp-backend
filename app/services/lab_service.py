import json
import uuid
from datetime import date, datetime, timezone
from typing import Dict, List, Optional

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.redis import redis_client
from app.models.apqp import DMPActivity, Project, ProjectGate
from app.models.identity import User
from app.models.lab import LabMicroplan, LabTestOrder
from app.schemas.apqp import UserRefOut
from app.schemas.lab import (
    LabCustomerWiseRowOut,
    LabMetricsBucketOut,
    LabMicroplanCreateRequest,
    LabMicroplanDetailResponse,
    LabMonitoringDashboardResponse,
    LabProjectWiseRowOut,
    LabTestOrderCreateRequest,
    LabTestOrderOut,
    LabTestOrderUpdateRequest,
)

LAB_DASHBOARD_CACHE_TTL = 300
DMP_LAB_KEYWORDS = ("DVP", "UPPT", "HVPT", "PROTOTYPE", "VALIDATION", "TRIAL")


class LabTestingService:
    """Manages DMP-driven Lab Microplans, Lab Test Orders, and the 3-way Lab Monitoring Dashboard."""

    @classmethod
    async def invalidate_lab_cache(cls, plant_location: str) -> None:
        await redis_client.delete(
            "dashboard:lab:ALL",
            f"dashboard:lab:{plant_location.strip().upper()}",
        )

    @staticmethod
    async def _generate_code(
        db: AsyncSession, model_cls, column_attr, prefix_tag: str
    ) -> str:
        year = datetime.now(timezone.utc).year
        prefix = f"{prefix_tag}-{year}-"
        seq = (
            await db.execute(
                select(func.count(model_cls.id)).where(column_attr.like(f"{prefix}%"))
            )
        ).scalar_one() + 1
        candidate = f"{prefix}{seq:04d}"
        while (
            await db.execute(select(model_cls.id).where(column_attr == candidate))
        ).scalar_one_or_none():
            seq += 1
            candidate = f"{prefix}{seq:04d}"
        return candidate

    @staticmethod
    def derive_test_status(
        order: LabTestOrder,
        explicit_status: Optional[str] = None,
        today: Optional[date] = None,
    ) -> str:
        ref_today = today or datetime.now(timezone.utc).date()
        deadline = order.plan_end_date or order.dmp_window_end_date

        # Completed path
        if (
            order.actual_end_date is not None
            or explicit_status in ("COMPLETED_ON_TIME", "COMPLETED_WITH_DELAY")
        ):
            if order.actual_end_date is None:
                order.actual_end_date = ref_today
            if order.actual_start_date is None:
                order.actual_start_date = order.plan_start_date or order.actual_end_date

            breached_plan = bool(deadline and order.actual_end_date > deadline)
            breached_dmp = bool(
                order.dmp_window_end_date and order.actual_end_date > order.dmp_window_end_date
            )
            order.is_delayed_vs_dmp = breached_plan or breached_dmp
            return "COMPLETED_WITH_DELAY" if order.is_delayed_vs_dmp else "COMPLETED_ON_TIME"

        # Overdue check for incomplete tests
        if deadline and deadline < ref_today:
            order.is_delayed_vs_dmp = True
            return "OVERDUE"

        order.is_delayed_vs_dmp = False
        if order.actual_start_date is not None or explicit_status == "IN_PROCESS":
            return "IN_PROCESS"

        return explicit_status or "PLANNED"

    @classmethod
    def serialize_test_order(
        cls, order: LabTestOrder, project: Project
    ) -> LabTestOrderOut:
        today = datetime.now(timezone.utc).date()
        effective_status = cls.derive_test_status(order, order.status, today)
        deadline = order.plan_end_date or order.dmp_window_end_date

        slip_days: Optional[int] = None
        if deadline:
            if order.actual_end_date:
                slip_days = (order.actual_end_date - deadline).days
            elif deadline < today:
                slip_days = (today - deadline).days
            else:
                slip_days = 0

        return LabTestOrderOut(
            id=order.id,
            microplan_id=order.microplan_id,
            project_id=project.id,
            project_code=project.project_code,
            customer_name=project.customer_name,
            model_name=project.model_name,
            plant_location=project.plant_location,
            linked_dmp_activity_id=order.linked_dmp_activity_id,
            linked_dmp_activity_name=(
                order.linked_dmp_activity.activity_name
                if getattr(order, "linked_dmp_activity", None)
                else None
            ),
            test_code=order.test_code,
            test_name=order.test_name,
            test_category=order.test_category,
            test_standard=order.test_standard,
            part_number_ref=order.part_number_ref,
            sample_qty=order.sample_qty,
            dmp_window_end_date=order.dmp_window_end_date,
            plan_start_date=order.plan_start_date,
            plan_end_date=order.plan_end_date,
            actual_start_date=order.actual_start_date,
            actual_end_date=order.actual_end_date,
            slip_days=slip_days,
            status=effective_status,
            result_verdict=order.result_verdict,
            is_delayed_vs_dmp=order.is_delayed_vs_dmp,
            assigned_lab_engineer=(
                UserRefOut.model_validate(order.assigned_lab_engineer)
                if getattr(order, "assigned_lab_engineer", None)
                else None
            ),
            verified_by=(
                UserRefOut.model_validate(order.verified_by)
                if getattr(order, "verified_by", None)
                else None
            ),
            report_url=order.report_url,
            remarks=order.remarks,
            created_at=order.created_at,
            updated_at=order.updated_at,
        )

    @classmethod
    def compute_metrics_bucket(cls, orders: List[LabTestOrder]) -> LabMetricsBucketOut:
        today = datetime.now(timezone.utc).date()
        planned = 0
        on_time = 0
        in_process = 0
        with_delay = 0
        overdue = 0

        for o in orders:
            st = cls.derive_test_status(o, o.status, today)
            if st == "PLANNED":
                planned += 1
            elif st == "IN_PROCESS":
                in_process += 1
            elif st == "COMPLETED_ON_TIME":
                on_time += 1
            elif st == "COMPLETED_WITH_DELAY":
                with_delay += 1
            elif st == "OVERDUE":
                overdue += 1

        total = len(orders)
        completed_total = on_time + with_delay
        on_time_rate = (
            round((on_time / completed_total) * 100.0, 1) if completed_total > 0 else 100.0
        )

        return LabMetricsBucketOut(
            planned_test=planned,
            completed_on_time=on_time,
            in_process=in_process,
            complete_with_delay=with_delay,
            overdue=overdue,
            total_tests=total,
            on_time_rate_pct=on_time_rate,
        )

    @classmethod
    async def create_or_sync_microplan(
        cls,
        db: AsyncSession,
        project: Project,
        payload: LabMicroplanCreateRequest,
        actor: User,
    ) -> LabMicroplanDetailResponse:
        existing = (
            await db.execute(
                select(LabMicroplan).where(LabMicroplan.project_id == project.id)
            )
        ).scalar_one_or_none()

        if existing:
            microplan = existing
            microplan.lab_location = payload.lab_location
            if payload.title:
                microplan.title = payload.title.strip()
            if payload.remarks is not None:
                microplan.remarks = payload.remarks
        else:
            code = await cls._generate_code(
                db, LabMicroplan, LabMicroplan.microplan_code, "LMP"
            )
            microplan = LabMicroplan(
                project_id=project.id,
                microplan_code=code,
                title=(
                    payload.title.strip()
                    if payload.title
                    else f"{project.customer_name} {project.model_name} — Lab Validation Microplan"
                ),
                lab_location=payload.lab_location,
                status="ACTIVE",
                prepared_by_id=actor.id,
                remarks=payload.remarks,
            )
            db.add(microplan)
            await db.flush()

        if payload.auto_sync_from_dmp:
            await cls._sync_dmp_validation_tasks(db, project, microplan, actor)

        await db.commit()
        await cls.invalidate_lab_cache(project.plant_location)
        return await cls.get_project_microplan(db, project)

    @classmethod
    async def _sync_dmp_validation_tasks(
        cls,
        db: AsyncSession,
        project: Project,
        microplan: LabMicroplan,
        actor: User,
    ) -> int:
        """Pulls validation/testing DMP activities and creates/updates matching LabTestOrders."""
        dmp_acts = (
            (
                await db.execute(
                    select(DMPActivity)
                    .join(ProjectGate, DMPActivity.gate_id == ProjectGate.id)
                    .where(
                        DMPActivity.project_id == project.id,
                        DMPActivity.is_applicable.is_(True),
                    )
                    .order_by(ProjectGate.gate_number.asc(), DMPActivity.serial_no.asc())
                )
            )
            .scalars()
            .all()
        )

        existing_orders_by_dmp = {
            o.linked_dmp_activity_id: o
            for o in (
                await db.execute(
                    select(LabTestOrder).where(
                        LabTestOrder.microplan_id == microplan.id,
                        LabTestOrder.linked_dmp_activity_id.is_not(None),
                    )
                )
            )
            .scalars()
            .all()
        }

        primary_part = (
            project.customer_part_numbers[0] if project.customer_part_numbers else None
        )
        synced = 0

        for act in dmp_acts:
            upper_name = act.activity_name.upper()
            if not any(kw in upper_name for kw in DMP_LAB_KEYWORDS):
                continue

            if act.id in existing_orders_by_dmp:
                order = existing_orders_by_dmp[act.id]
                order.dmp_window_end_date = act.plan_end_date
                if not order.plan_start_date:
                    order.plan_start_date = act.plan_start_date
                if not order.plan_end_date:
                    order.plan_end_date = act.plan_end_date
                order.status = cls.derive_test_status(order, order.status)
            else:
                test_code = await cls._generate_code(
                    db, LabTestOrder, LabTestOrder.test_code, "LAB"
                )
                cat = "PV_VALIDATION" if "HVPT" in upper_name else "DVP_VALIDATION"
                order = LabTestOrder(
                    microplan_id=microplan.id,
                    project_id=project.id,
                    linked_dmp_activity_id=act.id,
                    test_code=test_code,
                    test_name=act.activity_name,
                    test_category=cat,
                    part_number_ref=primary_part,
                    sample_qty=3,
                    dmp_window_end_date=act.plan_end_date,
                    plan_start_date=act.plan_start_date,
                    plan_end_date=act.plan_end_date,
                    assigned_lab_engineer_id=act.owner_user_id or actor.id,
                )
                order.status = cls.derive_test_status(order)
                db.add(order)
                synced += 1

        return synced

    @classmethod
    async def get_project_microplan(
        cls, db: AsyncSession, project: Project
    ) -> LabMicroplanDetailResponse:
        stmt = (
            select(LabMicroplan)
            .options(
                selectinload(LabMicroplan.prepared_by),
                selectinload(LabMicroplan.approved_by),
                selectinload(LabMicroplan.test_orders).selectinload(
                    LabTestOrder.linked_dmp_activity
                ),
                selectinload(LabMicroplan.test_orders).selectinload(
                    LabTestOrder.assigned_lab_engineer
                ),
                selectinload(LabMicroplan.test_orders).selectinload(
                    LabTestOrder.verified_by
                ),
            )
            .where(LabMicroplan.project_id == project.id)
        )
        microplan = (await db.execute(stmt)).scalar_one_or_none()
        if not microplan:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Lab Microplan has not been initialized for this project yet.",
            )

        orders_out = [
            cls.serialize_test_order(o, project) for o in microplan.test_orders
        ]
        metrics = cls.compute_metrics_bucket(microplan.test_orders)

        return LabMicroplanDetailResponse(
            id=microplan.id,
            project_id=project.id,
            project_code=project.project_code,
            customer_name=project.customer_name,
            model_name=project.model_name,
            plant_location=project.plant_location,
            microplan_code=microplan.microplan_code,
            title=microplan.title,
            lab_location=microplan.lab_location,
            status=microplan.status,
            prepared_by=UserRefOut.model_validate(microplan.prepared_by),
            approved_by=(
                UserRefOut.model_validate(microplan.approved_by)
                if microplan.approved_by
                else None
            ),
            approved_at=microplan.approved_at,
            remarks=microplan.remarks,
            metrics=metrics,
            test_orders=orders_out,
            created_at=microplan.created_at,
            updated_at=microplan.updated_at,
        )

    @classmethod
    async def add_test_order(
        cls,
        db: AsyncSession,
        project: Project,
        payload: LabTestOrderCreateRequest,
        actor: User,
    ) -> LabTestOrderOut:
        microplan = (
            await db.execute(
                select(LabMicroplan).where(LabMicroplan.project_id == project.id)
            )
        ).scalar_one_or_none()
        if not microplan:
            code = await cls._generate_code(
                db, LabMicroplan, LabMicroplan.microplan_code, "LMP"
            )
            microplan = LabMicroplan(
                project_id=project.id,
                microplan_code=code,
                title=f"{project.customer_name} {project.model_name} — Lab Validation Microplan",
                lab_location="CENTRAL_LAB",
                status="ACTIVE",
                prepared_by_id=actor.id,
            )
            db.add(microplan)
            await db.flush()

        dmp_window_end: Optional[date] = None
        plan_start = payload.plan_start_date
        plan_end = payload.plan_end_date

        if payload.linked_dmp_activity_id:
            dmp_act = (
                await db.execute(
                    select(DMPActivity).where(
                        DMPActivity.id == payload.linked_dmp_activity_id,
                        DMPActivity.project_id == project.id,
                    )
                )
            ).scalar_one_or_none()
            if not dmp_act:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Linked DMP activity not found in this project.",
                )
            dmp_window_end = dmp_act.plan_end_date
            plan_start = plan_start or dmp_act.plan_start_date
            plan_end = plan_end or dmp_act.plan_end_date

        test_code = await cls._generate_code(
            db, LabTestOrder, LabTestOrder.test_code, "LAB"
        )
        order = LabTestOrder(
            microplan_id=microplan.id,
            project_id=project.id,
            linked_dmp_activity_id=payload.linked_dmp_activity_id,
            test_code=test_code,
            test_name=payload.test_name.strip(),
            test_category=payload.test_category,
            test_standard=payload.test_standard,
            part_number_ref=payload.part_number_ref,
            sample_qty=payload.sample_qty,
            dmp_window_end_date=dmp_window_end,
            plan_start_date=plan_start,
            plan_end_date=plan_end,
            assigned_lab_engineer_id=payload.assigned_lab_engineer_id or actor.id,
            remarks=payload.remarks,
        )
        order.status = cls.derive_test_status(order)

        db.add(order)
        await db.commit()
        await cls.invalidate_lab_cache(project.plant_location)

        hydrated = (
            await db.execute(
                select(LabTestOrder)
                .options(
                    selectinload(LabTestOrder.linked_dmp_activity),
                    selectinload(LabTestOrder.assigned_lab_engineer),
                    selectinload(LabTestOrder.verified_by),
                )
                .where(LabTestOrder.id == order.id)
            )
        ).scalar_one()
        return cls.serialize_test_order(hydrated, project)

    @classmethod
    async def update_test_order(
        cls,
        db: AsyncSession,
        order: LabTestOrder,
        payload: LabTestOrderUpdateRequest,
        actor: User,
    ) -> LabTestOrderOut:
        updates = payload.model_dump(exclude_unset=True)
        explicit_status = updates.pop("status", None)

        for field, val in updates.items():
            setattr(order, field, val)

        if (
            order.plan_start_date
            and order.plan_end_date
            and order.plan_end_date < order.plan_start_date
        ):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="plan_end_date cannot be earlier than plan_start_date.",
            )

        if (
            order.actual_start_date
            and order.actual_end_date
            and order.actual_end_date < order.actual_start_date
        ):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="actual_end_date cannot be earlier than actual_start_date.",
            )

        order.status = cls.derive_test_status(order, explicit_status=explicit_status)
        if order.status in ("COMPLETED_ON_TIME", "COMPLETED_WITH_DELAY") and not order.verified_by_id:
            order.verified_by_id = actor.id

        await db.commit()
        await cls.invalidate_lab_cache(order.project.plant_location)

        hydrated = (
            await db.execute(
                select(LabTestOrder)
                .options(
                    selectinload(LabTestOrder.project),
                    selectinload(LabTestOrder.linked_dmp_activity),
                    selectinload(LabTestOrder.assigned_lab_engineer),
                    selectinload(LabTestOrder.verified_by),
                )
                .where(LabTestOrder.id == order.id)
            )
        ).scalar_one()
        return cls.serialize_test_order(hydrated, hydrated.project)

    @classmethod
    async def get_monitoring_dashboard(
        cls,
        db: AsyncSession,
        plant_scope: str,
        bypass_cache: bool = False,
    ) -> LabMonitoringDashboardResponse:
        normalized_scope = plant_scope.strip().upper()
        cache_key = f"dashboard:lab:{normalized_scope}"

        if not bypass_cache:
            cached_raw = await redis_client.get(cache_key)
            if cached_raw:
                payload = json.loads(cached_raw)
                payload["cached"] = True
                return LabMonitoringDashboardResponse.model_validate(payload)

        proj_stmt = (
            select(Project)
            .options(selectinload(Project.gates))
            .order_by(Project.created_at.asc())
        )
        if normalized_scope != "ALL":
            proj_stmt = proj_stmt.where(Project.plant_location == normalized_scope)
        projects = (await db.execute(proj_stmt)).scalars().all()
        project_ids = [p.id for p in projects]

        microplans_by_proj: Dict[uuid.UUID, LabMicroplan] = {}
        orders_by_proj: Dict[uuid.UUID, List[LabTestOrder]] = {p.id: [] for p in projects}
        all_orders: List[LabTestOrder] = []

        if project_ids:
            mp_rows = (
                (
                    await db.execute(
                        select(LabMicroplan).where(
                            LabMicroplan.project_id.in_(project_ids)
                        )
                    )
                )
                .scalars()
                .all()
            )
            microplans_by_proj = {m.project_id: m for m in mp_rows}

            order_rows = (
                (
                    await db.execute(
                        select(LabTestOrder).where(
                            LabTestOrder.project_id.in_(project_ids)
                        )
                    )
                )
                .scalars()
                .all()
            )
            all_orders = list(order_rows)
            for o in all_orders:
                orders_by_proj.setdefault(o.project_id, []).append(o)

        total_overall = cls.compute_metrics_bucket(all_orders)

        project_wise: List[LabProjectWiseRowOut] = []
        cust_orders_map: Dict[str, List[LabTestOrder]] = {}
        cust_proj_count: Dict[str, int] = {}

        for proj in projects:
            p_orders = orders_by_proj.get(proj.id, [])
            p_bucket = cls.compute_metrics_bucket(p_orders)
            mp = microplans_by_proj.get(proj.id)
            project_wise.append(
                LabProjectWiseRowOut(
                    project_id=proj.id,
                    project_code=proj.project_code,
                    customer_name=proj.customer_name,
                    model_name=proj.model_name,
                    plant_location=proj.plant_location,
                    microplan_code=mp.microplan_code if mp else None,
                    **p_bucket.model_dump(),
                )
            )

            cust_key = proj.customer_name.strip().upper()
            cust_proj_count[cust_key] = cust_proj_count.get(cust_key, 0) + 1
            cust_orders_map.setdefault(cust_key, []).extend(p_orders)

        customer_wise: List[LabCustomerWiseRowOut] = []
        for cust_name, c_orders in sorted(cust_orders_map.items(), key=lambda x: x[0]):
            c_bucket = cls.compute_metrics_bucket(c_orders)
            customer_wise.append(
                LabCustomerWiseRowOut(
                    customer_name=cust_name,
                    project_count=cust_proj_count.get(cust_name, 0),
                    **c_bucket.model_dump(),
                )
            )

        response = LabMonitoringDashboardResponse(
            plant_scope=normalized_scope,
            generated_at=datetime.now(timezone.utc),
            cached=False,
            total_overall=total_overall,
            project_wise=project_wise,
            customer_wise=customer_wise,
        )

        await redis_client.setex(
            cache_key, LAB_DASHBOARD_CACHE_TTL, response.model_dump_json()
        )
        return response
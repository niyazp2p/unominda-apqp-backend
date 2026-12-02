import asyncio
import logging
import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Set
from zoneinfo import ZoneInfo

import redis.asyncio as aioredis
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import selectinload
from sqlalchemy.pool import NullPool

import app.models  # noqa: F401
from app.core.config import settings
from app.models.apqp import (
    ChecklistResponse,
    DMPActivity,
    Observation,
    Project,
    ProjectChecklist,
    ProjectGate,
)
from app.models.identity import User, UserSession
from app.services.checklist_service import ChecklistService
from app.services.email_service import EmailService
from app.worker.celery_app import celery_app

logger = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")


async def execute_overdue_sweep(dispatch_emails: bool = True) -> Dict[str, Any]:
    """
    Core async routine executed by Celery Beat at 00:00 IST (or on-demand by Admin):
      1. Flips OPEN observations with target_date < today_ist to OVERDUE (+ parent question).
      2. Flips uncompleted DMP activities with plan_end_date < today_ist to DELAYED.
      3. Recalculates Project Rating %, Grade (A-D), and Gate RAG indicators.
      4. Invalidates Redis Master Matrix caches.
      5. Emails consolidated escalation digests via Resend to assignees + upline managers.
    """
    today_ist = datetime.now(IST).date()

    worker_engine = create_async_engine(
        settings.DATABASE_URL,
        poolclass=NullPool,
        future=True,
    )
    worker_session_factory = async_sessionmaker(
        worker_engine, class_=AsyncSession, expire_on_commit=False
    )
    worker_redis = aioredis.from_url(
        settings.REDIS_URL, encoding="utf-8", decode_responses=True
    )

    affected_project_ids: Set[uuid.UUID] = set()
    user_digest: Dict[uuid.UUID, Dict[str, Any]] = {}

    def _ensure_recipient_bucket(user: User) -> Dict[str, Any]:
        if user.id not in user_digest:
            cc_mail = (
                user.upline_manager.email
                if user.upline_manager
                and user.upline_manager.is_active
                and not user.upline_manager.is_deleted
                else None
            )
            user_digest[user.id] = {
                "email": user.email,
                "name": user.full_name,
                "cc_email": cc_mail,
                "observations": [],
                "activities": [],
            }
        return user_digest[user.id]

    try:
        async with worker_session_factory() as db:
            # 1. Sweep overdue Observations
            obs_stmt = (
                select(Observation)
                .options(
                    selectinload(Observation.project),
                    selectinload(Observation.checklist),
                    selectinload(Observation.response),
                    selectinload(Observation.assigned_to).selectinload(
                        User.upline_manager
                    ),
                )
                .where(
                    Observation.status == "OPEN",
                    Observation.target_date < today_ist,
                )
            )
            newly_overdue_obs = (await db.execute(obs_stmt)).scalars().all()

            for obs in newly_overdue_obs:
                obs.status = "OVERDUE"
                if obs.response and obs.response.status not in ("CLOSED", "NA"):
                    obs.response.status = "OVERDUE"

                affected_project_ids.add(obs.project_id)

                assignee = obs.assigned_to
                if assignee and assignee.is_active and not assignee.is_deleted:
                    bucket = _ensure_recipient_bucket(assignee)
                    bucket["observations"].append(
                        {
                            "ticket_number": obs.ticket_number,
                            "project_code": obs.project.project_code,
                            "plant_location": obs.project.plant_location,
                            "sop_code": obs.checklist.sop_code,
                            "item_code": obs.response.item_code,
                            "target_date": obs.target_date.isoformat(),
                            "issue_description": obs.issue_description,
                        }
                    )

            # 2. Sweep delayed DMP Activities
            dmp_stmt = (
                select(DMPActivity)
                .options(
                    selectinload(DMPActivity.gate).selectinload(ProjectGate.project).selectinload(
                        Project.responsible_dsn
                    ).selectinload(User.upline_manager),
                    selectinload(DMPActivity.owner).selectinload(User.upline_manager),
                )
                .where(
                    DMPActivity.is_applicable.is_(True),
                    DMPActivity.actual_end_date.is_(None),
                    DMPActivity.plan_end_date.is_not(None),
                    DMPActivity.plan_end_date < today_ist,
                    DMPActivity.status.in_(["NOT_STARTED", "IN_PROGRESS"]),
                )
            )
            newly_delayed_acts = (await db.execute(dmp_stmt)).scalars().all()

            for act in newly_delayed_acts:
                gate = act.gate
                if gate.status in ("COMPLETED", "CLOSED_WITH_DELAY"):
                    continue

                act.status = "DELAYED"
                affected_project_ids.add(act.project_id)

                owner = act.owner or gate.project.responsible_dsn
                if owner and owner.is_active and not owner.is_deleted:
                    bucket = _ensure_recipient_bucket(owner)
                    bucket["activities"].append(
                        {
                            "project_code": gate.project.project_code,
                            "plant_location": gate.project.plant_location,
                            "gate_number": gate.gate_number,
                            "activity_name": act.activity_name,
                            "plan_end_date": act.plan_end_date.isoformat(),
                        }
                    )

            await db.flush()

            # 3. Recalculate Project Rating %, Grade (A-D), and Gate RAG for all affected projects
            for pid in affected_project_ids:
                await ChecklistService.recalculate_project_health(
                    db=db,
                    project_id=pid,
                    redis_conn=worker_redis,
                )

            await db.commit()

        # 4. Dispatch consolidated escalation digests via Resend
        emails_dispatched = 0
        if dispatch_emails:
            for recipient in user_digest.values():
                await EmailService.send_overdue_escalation_alert(
                    recipient_email=recipient["email"],
                    recipient_name=recipient["name"],
                    cc_email=recipient["cc_email"],
                    overdue_observations=recipient["observations"],
                    delayed_activities=recipient["activities"],
                    as_of_date=today_ist.isoformat(),
                )
                emails_dispatched += 1

        summary = {
            "as_of_date_ist": today_ist.isoformat(),
            "observations_marked_overdue": len(newly_overdue_obs),
            "dmp_activities_marked_delayed": len(newly_delayed_acts),
            "projects_recalculated": len(affected_project_ids),
            "escalation_digests_sent": emails_dispatched,
        }
        logger.info("APQP overdue sweep completed: %s", summary)
        return summary

    finally:
        await worker_redis.aclose()
        await worker_engine.dispose()


async def execute_session_cleanup(retention_days: int = 30) -> int:
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    worker_engine = create_async_engine(settings.DATABASE_URL, poolclass=NullPool)
    worker_session_factory = async_sessionmaker(
        worker_engine, class_=AsyncSession, expire_on_commit=False
    )
    try:
        async with worker_session_factory() as db:
            stmt = delete(UserSession).where(
                (UserSession.expires_at < cutoff)
                | ((UserSession.is_revoked.is_(True)) & (UserSession.last_active_at < cutoff))
            )
            result = await db.execute(stmt)
            await db.commit()
            return result.rowcount or 0
    finally:
        await worker_engine.dispose()


@celery_app.task(
    name="app.worker.tasks.nightly_overdue_escalation_sweep",
    bind=True,
    max_retries=3,
    default_retry_delay=60,
)
def nightly_overdue_escalation_sweep(self, dispatch_emails: bool = True) -> Dict[str, Any]:
    try:
        return asyncio.run(execute_overdue_sweep(dispatch_emails=dispatch_emails))
    except Exception as exc:
        logger.exception("Nightly overdue sweep failed; retrying...")
        raise self.retry(exc=exc)


@celery_app.task(name="app.worker.tasks.cleanup_stale_sessions")
def cleanup_stale_sessions(retention_days: int = 30) -> Dict[str, Any]:
    deleted_count = asyncio.run(execute_session_cleanup(retention_days=retention_days))
    return {"deleted_stale_sessions": deleted_count}
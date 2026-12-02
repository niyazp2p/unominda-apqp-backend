from celery import Celery
from celery.schedules import crontab

from app.core.config import settings

celery_app = Celery(
    "unominda_apqp_worker",
    broker=settings.REDIS_URL,
    backend=settings.REDIS_URL,
    include=["app.worker.tasks"],
)

celery_app.conf.update(
    timezone="Asia/Kolkata",
    enable_utc=True,
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    task_track_started=True,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    broker_connection_retry_on_startup=True,
    beat_schedule={
        "nightly-overdue-escalation-sweep-ist": {
            "task": "app.worker.tasks.nightly_overdue_escalation_sweep",
            "schedule": crontab(hour=0, minute=0),
        },
        "nightly-stale-session-cleanup-ist": {
            "task": "app.worker.tasks.cleanup_stale_sessions",
            "schedule": crontab(hour=2, minute=0),
        },
    },
)
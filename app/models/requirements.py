import uuid
from datetime import date, datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class ProjectRequirement(Base):
    """
    Granular business & engineering requirements created inside an Uno Minda APQP project
    during project initiation (distinct from macro DMP schedule activities).
    """

    __tablename__ = "project_requirements"
    __table_args__ = (
        UniqueConstraint(
            "project_id", "req_code", name="uq_project_requirements_project_code"
        ),
        Index("ix_project_requirements_project_status", "project_id", "status"),
        Index("ix_project_requirements_requested_on", "project_id", "requested_on"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    req_code: Mapped[str] = mapped_column(
        String(20), nullable=False, comment="e.g., REQ-0267"
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Optional cross-links to customer part number & category
    part_number_ref: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    category: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default="ENGINEERING",
        comment="ENGINEERING | TOOLING | MATERIAL | REGULATORY | PACKAGING | COSTING",
    )
    priority: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="MEDIUM",
        comment="HIGH | MEDIUM | LOW",
    )
    status: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
        default="PENDING_REVIEW",
        comment="DRAFT | PENDING_REVIEW | IN_REVIEW | APPROVED | REJECTED | ARCHIVED",
    )

    # Conversion tracking ("Converted to Projects" / DMP Activity link)
    is_converted: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    converted_dmp_activity_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("dmp_activities.id", ondelete="SET NULL"),
        nullable=True,
    )
    converted_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # Ownership & Reviewer Attribution
    requested_by_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    assigned_reviewer_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    reviewed_by_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    review_remarks: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # Dates
    requested_on: Mapped[date] = mapped_column(
        Date, nullable=False, server_default=func.current_date()
    )
    target_due_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    # Relationships
    project = relationship("Project", foreign_keys=[project_id])
    requested_by = relationship("User", foreign_keys=[requested_by_id])
    assigned_reviewer = relationship("User", foreign_keys=[assigned_reviewer_id])
    reviewed_by = relationship("User", foreign_keys=[reviewed_by_id])
    converted_dmp_activity = relationship(
        "DMPActivity", foreign_keys=[converted_dmp_activity_id]
    )
    audit_logs: Mapped[List["RequirementAuditLog"]] = relationship(
        "RequirementAuditLog",
        back_populates="requirement",
        cascade="all, delete-orphan",
        order_by="RequirementAuditLog.created_at.desc()",
    )


class RequirementAuditLog(Base):
    """Immutable state-transition and edit history for each ProjectRequirement."""

    __tablename__ = "requirement_audit_logs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    requirement_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("project_requirements.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    action: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        comment="CREATED | UPDATED | SUBMITTED_FOR_REVIEW | IN_REVIEW | APPROVED | REJECTED | CONVERTED | ARCHIVED | RESTORED",
    )
    from_status: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)
    to_status: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)
    actor_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    remarks: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    metadata_json: Mapped[Dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default="{}"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    requirement: Mapped["ProjectRequirement"] = relationship(
        "ProjectRequirement", back_populates="audit_logs"
    )
    actor = relationship("User", foreign_keys=[actor_id])
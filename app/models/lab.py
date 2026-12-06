import uuid
from datetime import date, datetime
from typing import List, Optional

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class LabMicroplan(Base):
    """
    Master Lab Microplan header per APQP Project.
    Synchronizes target validation windows from the project's DMP activities (DVP&R, UPPT, HVPT).
    """
    __tablename__ = "lab_microplans"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("projects.id", ondelete="CASCADE"),
        unique=True,
        index=True,
        nullable=False,
    )
    microplan_code: Mapped[str] = mapped_column(
        String(40), unique=True, index=True, nullable=False
    )  # e.g., LMP-2026-0001
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    lab_location: Mapped[str] = mapped_column(
        String(80), default="CENTRAL_LAB", server_default="CENTRAL_LAB", nullable=False
    )  # CENTRAL_LAB | BWL_LAB | GUJ_LAB | SUK_LAB | EXTERNAL_NABL
    status: Mapped[str] = mapped_column(
        String(30), index=True, default="ACTIVE", server_default="ACTIVE", nullable=False
    )  # DRAFT | ACTIVE | COMPLETED

    prepared_by_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    approved_by_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    approved_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    remarks: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    project = relationship("Project", foreign_keys=[project_id])
    prepared_by = relationship("User", foreign_keys=[prepared_by_id])
    approved_by = relationship("User", foreign_keys=[approved_by_id])
    test_orders: Mapped[List["LabTestOrder"]] = relationship(
        "LabTestOrder",
        back_populates="microplan",
        cascade="all, delete-orphan",
        order_by="LabTestOrder.plan_end_date.asc().nulls_last(), LabTestOrder.created_at.asc()",
    )


class LabTestOrder(Base):
    """
    Individual Lab Test line item inside a Lab Microplan.
    Pulls time-frame bounds from a linked DMPActivity and tracks execution across
    PLANNED -> IN_PROCESS -> COMPLETED_ON_TIME / COMPLETED_WITH_DELAY / OVERDUE.
    """
    __tablename__ = "lab_test_orders"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    microplan_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("lab_microplans.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("projects.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    linked_dmp_activity_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("dmp_activities.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )

    test_code: Mapped[str] = mapped_column(
        String(40), unique=True, index=True, nullable=False
    )  # e.g., LAB-2026-0001
    test_name: Mapped[str] = mapped_column(String(255), nullable=False)
    test_category: Mapped[str] = mapped_column(
        String(50),
        default="DVP_VALIDATION",
        server_default="DVP_VALIDATION",
        nullable=False,
    )  # DVP_VALIDATION | MATERIAL | ENVIRONMENTAL | DIMENSIONAL_CMM | RELIABILITY | PV_VALIDATION
    test_standard: Mapped[Optional[str]] = mapped_column(
        String(120), nullable=True
    )  # e.g., JIS D 0203 / MSIL-STD-402
    part_number_ref: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    sample_qty: Mapped[int] = mapped_column(Integer, default=3, server_default="3", nullable=False)

    # Time-Frame Schedule (Synced from DMP or Microplan)
    dmp_window_end_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    plan_start_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    plan_end_date: Mapped[Optional[date]] = mapped_column(Date, index=True, nullable=True)
    actual_start_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    actual_end_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)

    # Execution & Result Governance
    status: Mapped[str] = mapped_column(
        String(30),
        index=True,
        default="PLANNED",
        server_default="PLANNED",
        nullable=False,
    )  # PLANNED | IN_PROCESS | COMPLETED_ON_TIME | COMPLETED_WITH_DELAY | OVERDUE
    result_verdict: Mapped[str] = mapped_column(
        String(20),
        default="PENDING",
        server_default="PENDING",
        nullable=False,
    )  # PENDING | PASS | FAIL | CONDITIONAL_PASS
    is_delayed_vs_dmp: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", index=True, nullable=False
    )

    assigned_lab_engineer_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), index=True, nullable=True
    )
    verified_by_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    report_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    remarks: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    microplan: Mapped["LabMicroplan"] = relationship(
        "LabMicroplan", back_populates="test_orders"
    )
    project = relationship("Project", foreign_keys=[project_id])
    linked_dmp_activity = relationship(
        "DMPActivity", foreign_keys=[linked_dmp_activity_id]
    )
    assigned_lab_engineer = relationship(
        "User", foreign_keys=[assigned_lab_engineer_id]
    )
    verified_by = relationship("User", foreign_keys=[verified_by_id])

    __table_args__ = (
        Index("ix_lab_test_orders_project_status", "project_id", "status"),
    )
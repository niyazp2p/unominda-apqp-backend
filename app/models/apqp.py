import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class Project(Base):
    """
    Master APQP Program entity replacing the top-level rows of the Master Matrix.
    Supports FMS (Full Model Service) and BTP (Build To Print) programs across plants,
    plus formal DMP Baseline Plan governance (DRAFT_PLAN -> PENDING_PLAN_APPROVAL -> APPROVED_BASELINE).
    """
    __tablename__ = "projects"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    project_code: Mapped[str] = mapped_column(
        String(50), unique=True, index=True, nullable=False
    )  # e.g., PRJ-2026-001
    development_type: Mapped[str] = mapped_column(
        String(20), index=True, default="BTP", nullable=False
    )  # FMS | BTP
    customer_name: Mapped[str] = mapped_column(
        String(100), index=True, nullable=False
    )  # e.g., MSIL, TKML, SMG, M&M
    model_name: Mapped[str] = mapped_column(
        String(100), index=True, nullable=False
    )  # e.g., Y43, EO-100, YHB

    # Multi-part and product descriptors from DMP header
    customer_part_numbers: Mapped[List[str]] = mapped_column(
        JSONB, default=list, nullable=False
    )
    customer_product_names: Mapped[List[str]] = mapped_column(
        JSONB, default=list, nullable=False
    )
    minda_product_names: Mapped[List[str]] = mapped_column(
        JSONB, default=list, nullable=False
    )
    umkl_code: Mapped[Optional[str]] = mapped_column(
        String(100), index=True, nullable=True
    )

    # Plant & Program Classification
    plant_location: Mapped[str] = mapped_column(
        String(50), index=True, default="BWL", nullable=False
    )  # BWL, GUJ, SUK
    category: Mapped[str] = mapped_column(
        String(20), default="A1", nullable=False
    )  # A1, G3, AS

    # MDS & Microplan Release Tracking
    mds_release_status: Mapped[str] = mapped_column(
        String(30), default="NOT_RELEASED", nullable=False
    )  # RELEASED | RE_CHECK | NOT_RELEASED
    mds_release_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    microplan_release_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)

    # Ownership & CFT Assignment
    responsible_dsn_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), index=True, nullable=False
    )
    team_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("teams.id", ondelete="SET NULL"), index=True, nullable=True
    )
    created_by_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )

    # DMP Baseline Plan Governance & Lock
    dmp_plan_status: Mapped[str] = mapped_column(
        String(30), index=True, default="DRAFT_PLAN", server_default="DRAFT_PLAN", nullable=False
    )  # DRAFT_PLAN | PENDING_PLAN_APPROVAL | APPROVED_BASELINE
    dmp_plan_submitted_by_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    dmp_plan_submitted_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    dmp_plan_approved_by_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    dmp_plan_approved_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    dmp_plan_approval_remarks: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Live Gate & Master Matrix Health Roll-up
    current_gate_number: Mapped[int] = mapped_column(
        Integer, default=1, index=True, nullable=False
    )  # 1..4
    overall_status: Mapped[str] = mapped_column(
        String(30), index=True, default="IN_PROGRESS", nullable=False
    )  # ON_TIME | IN_PROGRESS | DELAYED | POSTPONED | CLOSED_WITH_DELAY | RELEASED
    project_rating: Mapped[Decimal] = mapped_column(
        Numeric(5, 2), default=Decimal("100.00"), nullable=False
    )  # 0.00 to 100.00
    project_grade: Mapped[str] = mapped_column(
        String(2), index=True, default="A", nullable=False
    )  # A | B | C | D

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
    responsible_dsn: Mapped["User"] = relationship(
        "User", foreign_keys=[responsible_dsn_id]
    )
    created_by: Mapped["User"] = relationship(
        "User", foreign_keys=[created_by_id]
    )
    dmp_plan_submitted_by: Mapped[Optional["User"]] = relationship(
        "User", foreign_keys=[dmp_plan_submitted_by_id]
    )
    dmp_plan_approved_by: Mapped[Optional["User"]] = relationship(
        "User", foreign_keys=[dmp_plan_approved_by_id]
    )
    team: Mapped[Optional["Team"]] = relationship("Team", foreign_keys=[team_id])
    gates: Mapped[List["ProjectGate"]] = relationship(
        "ProjectGate",
        back_populates="project",
        cascade="all, delete-orphan",
        order_by="ProjectGate.gate_number",
    )
    deviations: Mapped[List["GateDeviation"]] = relationship(
        "GateDeviation",
        back_populates="project",
        cascade="all, delete-orphan",
        order_by="GateDeviation.created_at.desc()",
    )
    dmp_revisions: Mapped[List["DMPRevision"]] = relationship(
        "DMPRevision",
        back_populates="project",
        cascade="all, delete-orphan",
        order_by="DMPRevision.created_at.desc()",
    )
    milestones: Mapped[List["ProjectMilestone"]] = relationship(
        "ProjectMilestone",
        back_populates="project",
        cascade="all, delete-orphan",
        order_by="ProjectMilestone.plan_date.asc().nulls_last()",
    )
    checklists: Mapped[List["ProjectChecklist"]] = relationship(
        "ProjectChecklist",
        back_populates="project",
        cascade="all, delete-orphan",
    )
    observations: Mapped[List["Observation"]] = relationship(
        "Observation",
        back_populates="project",
        cascade="all, delete-orphan",
    )

    __table_args__ = (
        Index("ix_projects_plant_gate_grade", "plant_location", "current_gate_number", "project_grade"),
    )


class ProjectGate(Base):
    """
    Enforces the 4 mandatory Uno Minda APQP Stage-Gates, open-point locks,
    gate deviations, and Upline / Dual Admin sign-offs:
      1: Requirement Review
      2: Design Review
      3: Validation Review
      4: Release Approval
    """
    __tablename__ = "project_gates"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), index=True, nullable=False
    )
    gate_number: Mapped[int] = mapped_column(Integer, nullable=False)  # 1, 2, 3, 4
    gate_code: Mapped[str] = mapped_column(
        String(40), nullable=False
    )  # G1_REQUIREMENT_REVIEW, G2_DESIGN_REVIEW, G3_VALIDATION_REVIEW, G4_RELEASE_APPROVAL
    gate_name: Mapped[str] = mapped_column(String(80), nullable=False)

    status: Mapped[str] = mapped_column(
        String(30), index=True, default="LOCKED", nullable=False
    )  # LOCKED | IN_PROGRESS | PENDING_APPROVAL | COMPLETED | CLOSED_WITH_DELAY
    rag_indicator: Mapped[str] = mapped_column(
        String(15), default="YELLOW", nullable=False
    )  # GREEN | YELLOW | RED

    # Within-Gate Open-Point Lock State (Sprint 1 Wiring)
    has_open_points: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    is_gate_locked: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    lock_reason: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)

    # Engineer Gate Completion Submission -> Upline Escalation
    submitted_by_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    submitted_for_approval_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # Dual Administrative / Upline Digital Sign-Offs
    admin1_approved_by_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    admin1_approved_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    admin1_remarks: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    admin2_approved_by_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    admin2_approved_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    admin2_remarks: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    unlocked_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    completed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # Relationships
    project: Mapped["Project"] = relationship("Project", back_populates="gates")
    submitted_by: Mapped[Optional["User"]] = relationship(
        "User", foreign_keys=[submitted_by_id]
    )
    admin1_approved_by: Mapped[Optional["User"]] = relationship(
        "User", foreign_keys=[admin1_approved_by_id]
    )
    admin2_approved_by: Mapped[Optional["User"]] = relationship(
        "User", foreign_keys=[admin2_approved_by_id]
    )
    deviations: Mapped[List["GateDeviation"]] = relationship(
        "GateDeviation",
        back_populates="gate",
        cascade="all, delete-orphan",
        order_by="GateDeviation.created_at.desc()",
    )
    activities: Mapped[List["DMPActivity"]] = relationship(
        "DMPActivity",
        back_populates="gate",
        cascade="all, delete-orphan",
        order_by="DMPActivity.serial_no",
    )
    checklists: Mapped[List["ProjectChecklist"]] = relationship(
        "ProjectChecklist",
        back_populates="gate",
        cascade="all, delete-orphan",
    )
    transition_logs: Mapped[List["GateTransitionLog"]] = relationship(
        "GateTransitionLog",
        back_populates="gate",
        cascade="all, delete-orphan",
        order_by="GateTransitionLog.created_at.desc()",
    )

    __table_args__ = (
        UniqueConstraint("project_id", "gate_number", name="uq_project_gate_number"),
    )


class GateDeviation(Base):
    """
    Controlled engineering/customer deviation record allowing a Gate to proceed
    with time-bound open points under documented mitigation and approval.
    """
    __tablename__ = "gate_deviations"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    deviation_code: Mapped[str] = mapped_column(
        String(40), unique=True, index=True, nullable=False
    )  # e.g., DEV-2026-0001
    project_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), index=True, nullable=False
    )
    gate_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("project_gates.id", ondelete="CASCADE"), index=True, nullable=False
    )
    observation_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("observations.id", ondelete="SET NULL"), nullable=True
    )

    reason: Mapped[str] = mapped_column(Text, nullable=False)
    mitigation_plan: Mapped[str] = mapped_column(Text, nullable=False)
    expiry_date: Mapped[date] = mapped_column(Date, index=True, nullable=False)

    status: Mapped[str] = mapped_column(
        String(20), index=True, default="PENDING", server_default="PENDING", nullable=False
    )  # PENDING | APPROVED | REJECTED | EXPIRED

    requested_by_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    approved_by_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    reviewer_remarks: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    project: Mapped["Project"] = relationship("Project", back_populates="deviations")
    gate: Mapped["ProjectGate"] = relationship("ProjectGate", back_populates="deviations")
    observation: Mapped[Optional["Observation"]] = relationship(
        "Observation", foreign_keys=[observation_id]
    )
    requested_by: Mapped["User"] = relationship("User", foreign_keys=[requested_by_id])
    approved_by: Mapped[Optional["User"]] = relationship("User", foreign_keys=[approved_by_id])

    __table_args__ = (
        Index("ix_gate_deviations_gate_status", "gate_id", "status"),
    )


class GateTransitionLog(Base):
    """Immutable compliance log recording every sign-off, plan approval, deviation, gate unlock, or blocked attempt."""
    __tablename__ = "gate_transition_logs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), index=True, nullable=False
    )
    gate_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("project_gates.id", ondelete="CASCADE"), index=True, nullable=False
    )
    actor_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    action: Mapped[str] = mapped_column(
        String(40), index=True, nullable=False
    )  # PLAN_SUBMITTED | PLAN_APPROVED | GATE_SUBMITTED | DEVIATION_LOGGED | DEVIATION_APPROVED | ADMIN1_SIGNED | ADMIN2_SIGNED | APPROVAL_REVOKED | GATE_UNLOCKED | TRANSITION_BLOCKED
    blocking_reasons: Mapped[List[Dict[str, Any]]] = mapped_column(
        JSONB, default=list, nullable=False
    )
    ip_address: Mapped[Optional[str]] = mapped_column(String(45), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True, nullable=False
    )

    gate: Mapped["ProjectGate"] = relationship("ProjectGate", back_populates="transition_logs")
    actor: Mapped[Optional["User"]] = relationship("User", foreign_keys=[actor_id])


class DMPRevision(Base):
    """
    Captures formal DMP revision baselines (e.g., 01 Initial Release) and
    the Prepared By / Verified By / Approved By header block.
    """
    __tablename__ = "dmp_revisions"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), index=True, nullable=False
    )
    revision_number: Mapped[str] = mapped_column(String(20), nullable=False)  # e.g., "01", "02"
    revision_note: Mapped[str] = mapped_column(
        String(255), default="Initial Release", nullable=False
    )
    revision_date: Mapped[date] = mapped_column(Date, nullable=False)

    prepared_by_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    verified_by_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    approved_by_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    snapshot_data: Mapped[Dict[str, Any]] = mapped_column(
        JSONB, default=dict, nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    project: Mapped["Project"] = relationship("Project", back_populates="dmp_revisions")
    prepared_by: Mapped["User"] = relationship("User", foreign_keys=[prepared_by_id])
    verified_by: Mapped[Optional["User"]] = relationship("User", foreign_keys=[verified_by_id])
    approved_by: Mapped[Optional["User"]] = relationship("User", foreign_keys=[approved_by_id])

    __table_args__ = (
        UniqueConstraint("project_id", "revision_number", name="uq_project_dmp_revision"),
    )


class DMPActivity(Base):
    """
    Individual APQP activity row inside the Design Micro Plan (DMP).
    Stores dual PLAN vs. ACTUAL dates, progress %, department, predecessor dependency,
    blocker flags, document links, and the 3-stage Maker -> Checker -> Approver chain.
    """
    __tablename__ = "dmp_activities"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), index=True, nullable=False
    )
    gate_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("project_gates.id", ondelete="CASCADE"), index=True, nullable=False
    )
    serial_no: Mapped[int] = mapped_column(Integer, nullable=False)
    apqp_sno: Mapped[Optional[str]] = mapped_column(
        String(20), nullable=True
    )  # Official APQP reference number (e.g., "2", "13", "21")
    activity_name: Mapped[str] = mapped_column(String(255), nullable=False)
    department: Mapped[str] = mapped_column(
        String(60), default="DESIGN", server_default="DESIGN", nullable=False
    )  # DESIGN | QUALITY | ENGINEERING | TOOLING | PURCHASE | MANUFACTURING

    is_applicable: Mapped[bool] = mapped_column(
        Boolean, default=True, nullable=False
    )  # False renders N/A on the DMP grid and excludes from Gate lock check
    is_mandatory: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    owner_user_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), index=True, nullable=True
    )
    depends_on_activity_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("dmp_activities.id", ondelete="SET NULL"), nullable=True
    )

    # Dual Timeline (PLAN vs ACTUAL)
    plan_start_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    plan_end_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    actual_start_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    actual_end_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)

    progress_pct: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )  # 0..100
    is_blocker: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", index=True, nullable=False
    )
    blocker_reason: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    document_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)

    # 3-Stage Maker -> Checker -> Approver Sign-Off Chain (Sprint 1 Wiring)
    signoff_stage: Mapped[str] = mapped_column(
        String(30),
        index=True,
        default="MAKER_DRAFT",
        server_default="MAKER_DRAFT",
        nullable=False,
    )  # MAKER_DRAFT | CHECKER_PENDING | APPROVER_PENDING | APPROVED
    maker_submitted_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    checker_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    checker_verified_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    approver_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    approver_approved_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    status: Mapped[str] = mapped_column(
        String(30), index=True, default="NOT_STARTED", nullable=False
    )  # NOT_STARTED | IN_PROGRESS | COMPLETED | DELAYED | POSTPONED | CLOSED_WITH_DELAY | NA
    remarks: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    gate: Mapped["ProjectGate"] = relationship("ProjectGate", back_populates="activities")
    owner: Mapped[Optional["User"]] = relationship("User", foreign_keys=[owner_user_id])
    checker: Mapped[Optional["User"]] = relationship("User", foreign_keys=[checker_id])
    approver: Mapped[Optional["User"]] = relationship("User", foreign_keys=[approver_id])
    depends_on: Mapped[Optional["DMPActivity"]] = relationship(
        "DMPActivity", remote_side=[id], foreign_keys=[depends_on_activity_id]
    )
    linked_checklists: Mapped[List["ProjectChecklist"]] = relationship(
        "ProjectChecklist",
        back_populates="linked_dmp_activity",
        foreign_keys="ProjectChecklist.linked_dmp_activity_id",
    )

    __table_args__ = (
        Index("ix_dmp_activities_gate_status", "gate_id", "status"),
    )


class ProjectMilestone(Base):
    """
    Top-of-Gantt milestone markers for:
      - CUSTOMER_OTS: PO/LOI, Tool Cutting, T0 & T1, ES2, PAV, PPAP, SOP
      - MINDA_INTERNAL: UPPT, HVPT
    """
    __tablename__ = "project_milestones"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), index=True, nullable=False
    )
    track: Mapped[str] = mapped_column(
        String(30), index=True, nullable=False
    )  # CUSTOMER_OTS | MINDA_INTERNAL
    milestone_code: Mapped[str] = mapped_column(String(40), nullable=False)
    milestone_label: Mapped[str] = mapped_column(String(120), nullable=False)
    plan_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    actual_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(
        String(25), default="PENDING", nullable=False
    )  # PENDING | ON_TIME | DELAYED | COMPLETED
    remarks: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    project: Mapped["Project"] = relationship("Project", back_populates="milestones")

    __table_args__ = (
        UniqueConstraint("project_id", "track", "milestone_code", name="uq_project_milestone_code"),
    )


class ChecklistTemplate(Base):
    """Standardized Uno Minda SOP Checksheet definitions (e.g., SOP_0703_F57)."""
    __tablename__ = "checklist_templates"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    sop_code: Mapped[str] = mapped_column(
        String(60), unique=True, index=True, nullable=False
    )  # e.g., SOP_0703_F57
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    gate_number: Mapped[int] = mapped_column(Integer, index=True, nullable=False)  # 1..4
    checkpoint_key: Mapped[str] = mapped_column(
        String(60), index=True, nullable=False
    )  # Maps to Master Matrix column (e.g., TEAM_FEASIBILITY, DFMEA_SYSTEM, DVP_R)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    items: Mapped[List["ChecklistTemplateItem"]] = relationship(
        "ChecklistTemplateItem",
        back_populates="template",
        cascade="all, delete-orphan",
        order_by="ChecklistTemplateItem.sort_order",
    )


class ChecklistTemplateItem(Base):
    """Standardized line-item review questions inside an SOP checksheet template."""
    __tablename__ = "checklist_template_items"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    template_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("checklist_templates.id", ondelete="CASCADE"), index=True, nullable=False
    )
    item_code: Mapped[str] = mapped_column(String(20), nullable=False)  # e.g., "1", "1.A", "12"
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False)
    question_text: Mapped[str] = mapped_column(Text, nullable=False)
    is_mandatory: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    template: Mapped["ChecklistTemplate"] = relationship(
        "ChecklistTemplate", back_populates="items"
    )

    __table_args__ = (
        UniqueConstraint("template_id", "item_code", name="uq_template_item_code"),
    )


class ProjectChecklist(Base):
    """
    Instantiated Quality Checksheet bound to a Project, Gate, and optional DMPActivity.
    Tracks DMP timeline adherence (is_delayed_vs_dmp) for EQ delay enforcement.
    """
    __tablename__ = "project_checklists"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), index=True, nullable=False
    )
    gate_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("project_gates.id", ondelete="CASCADE"), index=True, nullable=False
    )
    template_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("checklist_templates.id", ondelete="SET NULL"), nullable=True
    )
    linked_dmp_activity_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("dmp_activities.id", ondelete="SET NULL"), index=True, nullable=True
    )
    sop_code: Mapped[str] = mapped_column(String(60), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    checkpoint_key: Mapped[str] = mapped_column(String(60), index=True, nullable=False)

    part_number_ref: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    rev_no: Mapped[str] = mapped_column(String(20), default="01", nullable=False)
    review_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    is_delayed_vs_dmp: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", index=True, nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(30), index=True, default="IN_PROGRESS", nullable=False
    )  # ON_TIME | IN_PROGRESS | DELAYED | POSTPONED | CLOSED_WITH_DELAY | NA

    # Checksheet Verification & Approval Sign-offs
    verified_by_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    verified_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    approved_by_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    approved_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    project: Mapped["Project"] = relationship("Project", back_populates="checklists")
    gate: Mapped["ProjectGate"] = relationship("ProjectGate", back_populates="checklists")
    linked_dmp_activity: Mapped[Optional["DMPActivity"]] = relationship(
        "DMPActivity",
        back_populates="linked_checklists",
        foreign_keys=[linked_dmp_activity_id],
    )
    verified_by: Mapped[Optional["User"]] = relationship(
        "User", foreign_keys=[verified_by_id]
    )
    approved_by: Mapped[Optional["User"]] = relationship(
        "User", foreign_keys=[approved_by_id]
    )
    responses: Mapped[List["ChecklistResponse"]] = relationship(
        "ChecklistResponse",
        back_populates="checklist",
        cascade="all, delete-orphan",
        order_by="ChecklistResponse.sort_order",
    )
    observations: Mapped[List["Observation"]] = relationship(
        "Observation",
        back_populates="checklist",
        cascade="all, delete-orphan",
    )


class ChecklistResponse(Base):
    """Individual question row audited during an NPC / CFT Stage-Gate Review."""
    __tablename__ = "checklist_responses"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    checklist_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("project_checklists.id", ondelete="CASCADE"), index=True, nullable=False
    )
    item_code: Mapped[str] = mapped_column(String(20), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False)
    question_text: Mapped[str] = mapped_column(Text, nullable=False)

    status: Mapped[str] = mapped_column(
        String(20), index=True, default="OPEN", nullable=False
    )  # CLOSED | OPEN | OVERDUE | NA
    mom_notes: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True
    )  # Minutes of Meeting (MOM) column from SOP checksheet
    reviewed_by_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    checklist: Mapped["ProjectChecklist"] = relationship(
        "ProjectChecklist", back_populates="responses"
    )
    reviewed_by: Mapped[Optional["User"]] = relationship(
        "User", foreign_keys=[reviewed_by_id]
    )
    observations: Mapped[List["Observation"]] = relationship(
        "Observation",
        back_populates="response",
        cascade="all, delete-orphan",
    )


class Observation(Base):
    """
    Actionable defect / non-conformance ticket linked to a Checksheet item.
    Any OPEN or OVERDUE ticket blocks Gate transition unless waived by an approved GateDeviation.
    """
    __tablename__ = "observations"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    ticket_number: Mapped[str] = mapped_column(
        String(40), unique=True, index=True, nullable=False
    )  # e.g., OBS-2026-0001
    project_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), index=True, nullable=False
    )
    gate_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("project_gates.id", ondelete="CASCADE"), index=True, nullable=False
    )
    checklist_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("project_checklists.id", ondelete="CASCADE"), index=True, nullable=False
    )
    response_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("checklist_responses.id", ondelete="CASCADE"), index=True, nullable=False
    )

    issue_description: Mapped[str] = mapped_column(Text, nullable=False)
    action_plan: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    assigned_to_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), index=True, nullable=False
    )
    raised_by_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    target_date: Mapped[date] = mapped_column(Date, index=True, nullable=False)

    closed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    verified_by_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    evidence_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    closure_remarks: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    status: Mapped[str] = mapped_column(
        String(20), index=True, default="OPEN", nullable=False
    )  # OPEN | OVERDUE | CLOSED

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    project: Mapped["Project"] = relationship("Project", back_populates="observations")
    checklist: Mapped["ProjectChecklist"] = relationship(
        "ProjectChecklist", back_populates="observations"
    )
    response: Mapped["ChecklistResponse"] = relationship(
        "ChecklistResponse", back_populates="observations"
    )
    assigned_to: Mapped["User"] = relationship("User", foreign_keys=[assigned_to_id])
    raised_by: Mapped["User"] = relationship("User", foreign_keys=[raised_by_id])
    verified_by: Mapped[Optional["User"]] = relationship("User", foreign_keys=[verified_by_id])

    __table_args__ = (
        Index("ix_observations_gate_status", "gate_id", "status"),
        Index("ix_observations_status_target_date", "status", "target_date"),
    )
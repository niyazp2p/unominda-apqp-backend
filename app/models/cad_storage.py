import uuid
from datetime import datetime
from typing import List, Optional

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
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


class CadProduct(Base):
    """
    Top-level Product folder node inside a Project's CAD Vault (Category: PRODUCT).
    Acts as the mandatory parent container for all child CadPart folders.
    """

    __tablename__ = "cad_products"
    __table_args__ = (
        UniqueConstraint(
            "project_id", "product_code", name="uq_cad_products_project_code"
        ),
        Index("ix_cad_products_project_id", "project_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
    )
    product_code: Mapped[str] = mapped_column(
        String(30), nullable=False, comment="e.g., PRD-001"
    )
    product_name: Mapped[str] = mapped_column(String(200), nullable=False)
    umkl_code: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    customer_product_number: Mapped[Optional[str]] = mapped_column(
        String(100), nullable=True
    )
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Deterministic Cloudinary folder path: unominda-apqp/{plant}/{project_code}/{product_code}_{slug}
    cloudinary_folder_path: Mapped[str] = mapped_column(String(400), nullable=False)

    created_by_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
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
    created_by = relationship("User", foreign_keys=[created_by_id])
    parts: Mapped[List["CadPart"]] = relationship(
        "CadPart",
        back_populates="product",
        cascade="all, delete-orphan",
        order_by="CadPart.part_number.asc()",
    )
    documents: Mapped[List["CadDocument"]] = relationship(
        "CadDocument",
        back_populates="product",
        cascade="all, delete-orphan",
    )


class CadPart(Base):
    """
    Child Part folder node inside a CadProduct (Category: PART).
    Every Part is strictly owned by a parent Product (product_id NOT NULL).
    """

    __tablename__ = "cad_parts"
    __table_args__ = (
        UniqueConstraint(
            "product_id", "part_number", name="uq_cad_parts_product_part_number"
        ),
        Index("ix_cad_parts_project_product", "project_id", "product_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
    )
    product_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("cad_products.id", ondelete="CASCADE"),
        nullable=False,
    )
    part_number: Mapped[str] = mapped_column(
        String(100), nullable=False, comment="e.g., 83911-55T00-ZAM"
    )
    part_name: Mapped[str] = mapped_column(String(200), nullable=False)
    part_type: Mapped[str] = mapped_column(
        String(40),
        nullable=False,
        default="3D_COMPONENT",
        comment="3D_COMPONENT | SUB_ASSEMBLY | SHEET_METAL | PLASTIC_MOLD | BOUGHT_OUT",
    )
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Deterministic Cloudinary path: {product.cloudinary_folder_path}/parts/{part_number_slug}
    cloudinary_folder_path: Mapped[str] = mapped_column(String(450), nullable=False)

    assigned_engineer_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_by_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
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
    product: Mapped["CadProduct"] = relationship("CadProduct", back_populates="parts")
    assigned_engineer = relationship("User", foreign_keys=[assigned_engineer_id])
    created_by = relationship("User", foreign_keys=[created_by_id])
    documents: Mapped[List["CadDocument"]] = relationship(
        "CadDocument",
        back_populates="part",
        cascade="all, delete-orphan",
    )


class CadDocument(Base):
    """
    Versioned CAD binary / 2D drawing stored in Cloudinary and categorized under
    either PRODUCT (top-level assembly) or PART (child component of a Product).
    """

    __tablename__ = "cad_documents"
    __table_args__ = (
        CheckConstraint(
            "category IN ('PRODUCT', 'PART')",
            name="ck_cad_documents_category_valid",
        ),
        CheckConstraint(
            "(category = 'PRODUCT' AND part_id IS NULL) OR (category = 'PART' AND part_id IS NOT NULL)",
            name="ck_cad_documents_category_part_consistency",
        ),
        Index("ix_cad_documents_project_cat_latest", "project_id", "category", "is_latest_revision"),
        Index("ix_cad_documents_product_part", "product_id", "part_id"),
        Index("ix_cad_documents_sha256", "project_id", "sha256_checksum"),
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
    category: Mapped[str] = mapped_column(
        String(20), nullable=False, comment="PRODUCT | PART"
    )
    product_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("cad_products.id", ondelete="CASCADE"),
        nullable=False,
    )
    part_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("cad_parts.id", ondelete="CASCADE"),
        nullable=True,
    )
    sub_folder: Mapped[str] = mapped_column(
        String(40),
        nullable=False,
        default="3d_models",
        comment="product_cad | 3d_models | 2d_drawings | validation_reports",
    )

    doc_code: Mapped[str] = mapped_column(
        String(30), unique=True, index=True, nullable=False, comment="e.g., CAD-2026-0001"
    )
    file_name: Mapped[str] = mapped_column(String(255), nullable=False)
    base_name: Mapped[str] = mapped_column(
        String(255), nullable=False, comment="Normalized filename stem for revision grouping"
    )
    cad_format: Mapped[str] = mapped_column(
        String(20), nullable=False, index=True, comment="STEP, IGES, DWG, DXF, CATPART, PRT, SLDPRT, PDF, ZIP"
    )

    # Revision & Release Governance
    revision_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    revision_label: Mapped[str] = mapped_column(
        String(20), nullable=False, default="Rev 01"
    )
    is_latest_revision: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    status: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
        default="DRAFT",
        index=True,
        comment="DRAFT | UNDER_REVIEW | RELEASED | OBSOLETE",
    )
    gate_number: Mapped[int] = mapped_column(Integer, nullable=False, default=2)

    # Binary & Storage Analytics Metadata
    file_size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    sha256_checksum: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    # Cloudinary Asset Coordinates
    cloudinary_public_id: Mapped[str] = mapped_column(
        String(500), unique=True, nullable=False
    )
    cloudinary_resource_type: Mapped[str] = mapped_column(
        String(20), nullable=False, default="raw"
    )
    cloudinary_secure_url: Mapped[str] = mapped_column(String(600), nullable=False)
    cloudinary_version: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)

    # Ownership, Approval & APQP Cross-Links
    uploaded_by_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    approved_by_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    approved_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    linked_requirement_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("project_requirements.id", ondelete="SET NULL"),
        nullable=True,
    )
    linked_dmp_activity_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("dmp_activities.id", ondelete="SET NULL"),
        nullable=True,
    )
    remarks: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_deleted: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )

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
    product: Mapped["CadProduct"] = relationship("CadProduct", back_populates="documents")
    part: Mapped[Optional["CadPart"]] = relationship("CadPart", back_populates="documents")
    uploaded_by = relationship("User", foreign_keys=[uploaded_by_id])
    approved_by = relationship("User", foreign_keys=[approved_by_id])
    linked_requirement = relationship(
        "ProjectRequirement", foreign_keys=[linked_requirement_id]
    )
    linked_dmp_activity = relationship(
        "DMPActivity", foreign_keys=[linked_dmp_activity_id]
    )
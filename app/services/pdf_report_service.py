import hashlib
import io
import json
import uuid
from datetime import datetime, timezone
from typing import List, Optional, Tuple
from xml.sax.saxutils import escape

from fastapi import HTTPException, status
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    HRFlowable,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.apqp import (
    ChecklistResponse,
    Observation,
    Project,
    ProjectChecklist,
    ProjectGate,
)
from app.services.checklist_service import ChecklistService
from app.services.gatekeeper_service import GateTransitionManager


class PDFReportService:
    """Generates tamper-evident PDF Gate Sign-Off & Compliance Certificates."""

    BRAND_BLUE = colors.HexColor("#0056B3")
    DARK_NAVY = colors.HexColor("#1B365D")
    STEEL_BG = colors.HexColor("#D9E1F2")
    LIGHT_BG = colors.HexColor("#F8FAFC")
    BORDER_GRAY = colors.HexColor("#94A3B8")
    GREEN_BG = colors.HexColor("#DCFCE7")
    GREEN_TEXT = colors.HexColor("#166534")
    YELLOW_BG = colors.HexColor("#FEF9C3")
    YELLOW_TEXT = colors.HexColor("#854D0E")
    RED_BG = colors.HexColor("#FEE2E2")
    RED_TEXT = colors.HexColor("#991B1B")

    @staticmethod
    def _p(text: Optional[str], style: ParagraphStyle) -> Paragraph:
        """XML-safe Paragraph builder preventing crashes on '&', '<', or '>' in user input."""
        safe_text = escape(str(text)) if text is not None else ""
        return Paragraph(safe_text.replace("\n", "<br/>"), style)

    @staticmethod
    def _fmt_dt(dt: Optional[datetime]) -> str:
        return dt.strftime("%d-%b-%Y %H:%M UTC") if dt else "Pending"

    @staticmethod
    def _compute_certificate_hash(
        project: Project,
        gate: ProjectGate,
        completed_activities: int,
        closed_observations: int,
    ) -> str:
        """Computes a deterministic SHA-256 fingerprint over the Gate's compliance state."""
        canonical = {
            "project_id": str(project.id),
            "project_code": project.project_code,
            "gate_number": gate.gate_number,
            "gate_code": gate.gate_code,
            "gate_status": gate.status,
            "admin1_id": str(gate.admin1_approved_by_id) if gate.admin1_approved_by_id else None,
            "admin1_at": gate.admin1_approved_at.isoformat() if gate.admin1_approved_at else None,
            "admin2_id": str(gate.admin2_approved_by_id) if gate.admin2_approved_by_id else None,
            "admin2_at": gate.admin2_approved_at.isoformat() if gate.admin2_approved_at else None,
            "completed_activities": completed_activities,
            "closed_observations": closed_observations,
        }
        raw_bytes = json.dumps(canonical, sort_keys=True).encode("utf-8")
        return hashlib.sha256(raw_bytes).hexdigest().upper()

    @classmethod
    async def generate_gate_certificate_pdf(
        cls,
        db: AsyncSession,
        project_id: uuid.UUID,
        gate_number: int,
    ) -> Tuple[io.BytesIO, str]:
        """Builds the official Uno Minda Stage-Gate Sign-Off Certificate PDF in memory."""
        stmt = (
            select(Project)
            .options(
                selectinload(Project.responsible_dsn),
                selectinload(Project.team),
                selectinload(Project.gates).selectinload(ProjectGate.admin1_approved_by),
                selectinload(Project.gates).selectinload(ProjectGate.admin2_approved_by),
                selectinload(Project.gates).selectinload(ProjectGate.activities),
                selectinload(Project.gates)
                .selectinload(ProjectGate.checklists)
                .selectinload(ProjectChecklist.responses)
                .selectinload(ChecklistResponse.observations)
                .selectinload(Observation.assigned_to),
                selectinload(Project.gates)
                .selectinload(ProjectGate.checklists)
                .selectinload(ProjectChecklist.responses)
                .selectinload(ChecklistResponse.observations)
                .selectinload(Observation.verified_by),
            )
            .where(Project.id == project_id)
        )
        project = (await db.execute(stmt)).scalar_one_or_none()
        if not project:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Project not found."
            )

        gate = next((g for g in project.gates if g.gate_number == gate_number), None)
        if not gate:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Gate {gate_number} not found for this project.",
            )

        readiness = await GateTransitionManager.evaluate_gate_readiness(
            db, project_id, gate_number
        )
        is_officially_approved = gate.status in ("COMPLETED", "CLOSED_WITH_DELAY")

        # Collect unique observations under this gate
        gate_observations: List[Tuple[str, str, Observation]] = []
        seen_obs_ids = set()
        for chk in sorted(gate.checklists, key=lambda c: c.sop_code):
            for resp in sorted(chk.responses, key=lambda r: r.sort_order):
                for obs in sorted(resp.observations or [], key=lambda o: o.created_at):
                    if obs.id not in seen_obs_ids:
                        seen_obs_ids.add(obs.id)
                        gate_observations.append((chk.sop_code, resp.item_code, obs))

        closed_obs_count = sum(
            1 for _, _, o in gate_observations if o.status == "CLOSED"
        )
        sha256_hash = cls._compute_certificate_hash(
            project=project,
            gate=gate,
            completed_activities=readiness.completed_activities,
            closed_observations=closed_obs_count,
        )

        # Configure ReportLab Document & Styles
        buffer = io.BytesIO()
        doc = SimpleDocTemplate(
            buffer,
            pagesize=A4,
            leftMargin=14 * mm,
            rightMargin=14 * mm,
            topMargin=16 * mm,
            bottomMargin=18 * mm,
            title=f"Uno Minda Gate {gate_number} Certificate - {project.project_code}",
            author="Uno Minda APQP Compliance Engine",
        )

        base_styles = getSampleStyleSheet()
        style_section = ParagraphStyle(
            "SectionHeader",
            parent=base_styles["Heading3"],
            fontName="Helvetica-Bold",
            fontSize=10,
            textColor=cls.DARK_NAVY,
            spaceBefore=8,
            spaceAfter=4,
        )
        style_cell = ParagraphStyle(
            "TableCell",
            parent=base_styles["Normal"],
            fontName="Helvetica",
            fontSize=8,
            leading=10,
            textColor=colors.HexColor("#0F172A"),
        )
        style_cell_bold = ParagraphStyle(
            "TableCellBold",
            parent=style_cell,
            fontName="Helvetica-Bold",
        )
        style_mono = ParagraphStyle(
            "MonoHash",
            parent=style_cell,
            fontName="Courier-Bold",
            fontSize=7.5,
            leading=10,
            textColor=cls.DARK_NAVY,
        )

        story = []

        # -------------------------------------------------------------------
        # Top Brand & Certificate Banner
        # -------------------------------------------------------------------
        banner_title = (
            "APQP STAGE-GATE RELEASE & COMPLIANCE CERTIFICATE"
            if is_officially_approved
            else "APQP STAGE-GATE READINESS & AUDIT REPORT (DRAFT)"
        )
        banner_data = [
            [
                Paragraph(
                    "<b>UNO MINDA</b><br/><font size='7'>DRIVING THE NEW</font>",
                    ParagraphStyle(
                        "Brand",
                        fontName="Helvetica-Bold",
                        fontSize=12,
                        leading=14,
                        textColor=colors.white,
                        alignment=1,
                    ),
                ),
                Paragraph(
                    f"<b>{banner_title}</b><br/>"
                    f"<font size='8'>Uno Minda Kyoraku Ltd / SCS — Stage {gate.gate_number} of 4: {escape(gate.gate_name.upper())}</font>",
                    ParagraphStyle(
                        "BannerMain",
                        fontName="Helvetica-Bold",
                        fontSize=10.5,
                        leading=13,
                        textColor=colors.white,
                        alignment=1,
                    ),
                ),
            ]
        ]
        banner_table = Table(banner_data, colWidths=[38 * mm, 144 * mm])
        banner_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (0, 0), cls.BRAND_BLUE),
                    ("BACKGROUND", (1, 0), (1, 0), cls.DARK_NAVY),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("TOPPADDING", (0, 0), (-1, -1), 8),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
                    ("BOX", (0, 0), (-1, -1), 0.75, cls.DARK_NAVY),
                ]
            )
        )
        story.append(banner_table)
        story.append(Spacer(1, 5 * mm))

        # -------------------------------------------------------------------
        # Section 1: Program & Stage-Gate Identification
        # -------------------------------------------------------------------
        story.append(Paragraph("1. PROGRAM & STAGE-GATE IDENTIFICATION", style_section))

        part_nos = ", ".join(project.customer_part_numbers or ["N/A"])
        minda_prods = ", ".join(project.minda_product_names or ["N/A"])
        cft_name = project.team.name if project.team else "Unassigned"

        meta_rows = [
            [
                cls._p("Project Code", style_cell_bold),
                cls._p(project.project_code, style_cell),
                cls._p("Customer / Model", style_cell_bold),
                cls._p(f"{project.customer_name} — {project.model_name}", style_cell),
            ],
            [
                cls._p("Development Type", style_cell_bold),
                cls._p(f"{project.development_type} (Category: {project.category})", style_cell),
                cls._p("Plant Location", style_cell_bold),
                cls._p(project.plant_location, style_cell),
            ],
            [
                cls._p("Customer Part No(s)", style_cell_bold),
                cls._p(part_nos, style_cell),
                cls._p("UMKL Code", style_cell_bold),
                cls._p(project.umkl_code or "N/A", style_cell),
            ],
            [
                cls._p("Minda Product Name", style_cell_bold),
                cls._p(minda_prods, style_cell),
                cls._p("Responsible DSN / CFT", style_cell_bold),
                cls._p(f"{project.responsible_dsn.full_name} ({cft_name})", style_cell),
            ],
            [
                cls._p("Stage-Gate Evaluated", style_cell_bold),
                cls._p(f"Gate {gate.gate_number}: {gate.gate_name} ({gate.gate_code})", style_cell_bold),
                cls._p("Gate Status / Rating", style_cell_bold),
                cls._p(
                    f"{gate.status} | Rating: {project.project_rating:.2f}% (Grade {project.project_grade})",
                    style_cell_bold,
                ),
            ],
        ]
        meta_table = Table(meta_rows, colWidths=[36 * mm, 55 * mm, 36 * mm, 55 * mm])
        meta_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (0, -1), cls.STEEL_BG),
                    ("BACKGROUND", (2, 0), (2, -1), cls.STEEL_BG),
                    ("BACKGROUND", (1, 0), (1, -1), colors.white),
                    ("BACKGROUND", (3, 0), (3, -1), colors.white),
                    ("GRID", (0, 0), (-1, -1), 0.5, cls.BORDER_GRAY),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                    ("LEFTPADDING", (0, 0), (-1, -1), 5),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                ]
            )
        )
        story.append(meta_table)
        story.append(Spacer(1, 4 * mm))

        # -------------------------------------------------------------------
        # Section 2: System Gatekeeper 4-Point Compliance Verification
        # -------------------------------------------------------------------
        story.append(Paragraph("2. SYSTEM GATEKEEPER COMPLIANCE VERIFICATION", style_section))

        rule_rows = [
            [
                cls._p("Compliance Control", style_cell_bold),
                cls._p("Quantitative Metric", style_cell_bold),
                cls._p("Verdict", style_cell_bold),
            ],
            [
                cls._p("Rule 1: Sequential Gate Progression", style_cell),
                cls._p(
                    "Gate 1 Initial Entry"
                    if gate.gate_number == 1
                    else f"Prior Gate {gate.gate_number - 1} Completed",
                    style_cell,
                ),
                cls._p("PASS" if readiness.previous_gate_completed else "BLOCKED", style_cell_bold),
            ],
            [
                cls._p("Rule 2: 100% Applicable DMP Activities Complete", style_cell),
                cls._p(
                    f"{readiness.completed_activities} / {readiness.total_applicable_activities} Completed ({readiness.dmp_completion_percentage}%)",
                    style_cell,
                ),
                cls._p("PASS" if readiness.dmp_ready else "BLOCKED", style_cell_bold),
            ],
            [
                cls._p("Rule 3: Zero Open / Overdue Checksheet & Observation Items", style_cell),
                cls._p(
                    f"Open Items: {readiness.open_checklist_items} | Overdue Items: {readiness.overdue_checklist_items} | Active Tickets: {readiness.open_observations_count + readiness.overdue_observations_count}",
                    style_cell,
                ),
                cls._p("PASS" if readiness.checklists_ready else "BLOCKED", style_cell_bold),
            ],
            [
                cls._p("Rule 4: Dual Administrative Digital Sign-Off", style_cell),
                cls._p(
                    f"Admin 1: {'Signed' if readiness.admin1_signed else 'Pending'} | Admin 2: {'Signed' if readiness.admin2_signed else 'Pending'}",
                    style_cell,
                ),
                cls._p(
                    "PASS"
                    if (readiness.admin1_signed and readiness.admin2_signed)
                    else "PENDING",
                    style_cell_bold,
                ),
            ],
        ]
        rule_table = Table(rule_rows, colWidths=[72 * mm, 82 * mm, 28 * mm])
        rule_style_cmds = [
            ("BACKGROUND", (0, 0), (-1, 0), cls.STEEL_BG),
            ("GRID", (0, 0), (-1, -1), 0.5, cls.BORDER_GRAY),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("ALIGN", (2, 0), (2, -1), "CENTER"),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ]
        verdicts = [
            readiness.previous_gate_completed,
            readiness.dmp_ready,
            readiness.checklists_ready,
            readiness.admin1_signed and readiness.admin2_signed,
        ]
        for row_idx, passed in enumerate(verdicts, start=1):
            bg = cls.GREEN_BG if passed else cls.RED_BG
            rule_style_cmds.append(("BACKGROUND", (2, row_idx), (2, row_idx), bg))

        rule_table.setStyle(TableStyle(rule_style_cmds))
        story.append(rule_table)
        story.append(Spacer(1, 4 * mm))

        # -------------------------------------------------------------------
        # Section 3: Dual Administrative Digital Sign-Offs
        # -------------------------------------------------------------------
        story.append(Paragraph("3. DUAL ADMINISTRATIVE DIGITAL SIGN-OFFS", style_section))

        a1_user = gate.admin1_approved_by
        a2_user = gate.admin2_approved_by

        a1_sig_text = (
            f"Digitally Signed by {a1_user.full_name} ({a1_user.employee_id})"
            if a1_user
            else "AWAITING PRIMARY VERIFICATION"
        )
        a2_sig_text = (
            f"Digitally Signed by {a2_user.full_name} ({a2_user.employee_id})"
            if a2_user
            else "AWAITING FINAL RELEASE APPROVAL"
        )

        sig_rows = [
            [
                cls._p("PRIMARY VERIFIER (ADMIN 1)", style_cell_bold),
                cls._p("FINAL APPROVER (ADMIN 2)", style_cell_bold),
            ],
            [
                cls._p(f"<b>Signature:</b> {a1_sig_text}", style_cell),
                cls._p(f"<b>Signature:</b> {a2_sig_text}", style_cell),
            ],
            [
                cls._p(f"<b>Timestamp:</b> {cls._fmt_dt(gate.admin1_approved_at)}", style_cell),
                cls._p(f"<b>Timestamp:</b> {cls._fmt_dt(gate.admin2_approved_at)}", style_cell),
            ],
            [
                cls._p(f"<b>Remarks:</b> {gate.admin1_remarks or 'None'}", style_cell),
                cls._p(f"<b>Remarks:</b> {gate.admin2_remarks or 'None'}", style_cell),
            ],
        ]
        sig_table = Table(sig_rows, colWidths=[91 * mm, 91 * mm])
        sig_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), cls.STEEL_BG),
                    ("BACKGROUND", (0, 1), (0, -1), cls.GREEN_BG if a1_user else cls.LIGHT_BG),
                    ("BACKGROUND", (1, 1), (1, -1), cls.GREEN_BG if a2_user else cls.LIGHT_BG),
                    ("GRID", (0, 0), (-1, -1), 0.5, cls.BORDER_GRAY),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("TOPPADDING", (0, 0), (-1, -1), 5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                    ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ]
            )
        )
        story.append(sig_table)
        story.append(Spacer(1, 4 * mm))

        # -------------------------------------------------------------------
        # Section 4: Gate Quality Checksheet Summary
        # -------------------------------------------------------------------
        story.append(
            Paragraph(f"4. GATE {gate.gate_number} QUALITY CHECKSHEET SUMMARY", style_section)
        )

        chk_rows = [
            [
                cls._p("SOP Code", style_cell_bold),
                cls._p("Checksheet Title", style_cell_bold),
                cls._p("Rev", style_cell_bold),
                cls._p("Closed / Open / Overdue / N/A", style_cell_bold),
                cls._p("Status", style_cell_bold),
            ]
        ]
        for chk in sorted(gate.checklists, key=lambda c: c.sop_code):
            c_stats = ChecklistService.compute_checklist_counts(chk)
            chk_rows.append(
                [
                    cls._p(chk.sop_code, style_cell_bold),
                    cls._p(chk.title, style_cell),
                    cls._p(chk.rev_no, style_cell),
                    cls._p(
                        f"{c_stats['closed_count']} / {c_stats['open_count']} / {c_stats['overdue_count']} / {c_stats['na_count']}",
                        style_cell,
                    ),
                    cls._p(chk.status, style_cell_bold),
                ]
            )

        if len(chk_rows) == 1:
            chk_rows.append(
                [cls._p("No checksheets bound to this Gate.", style_cell), "", "", "", ""]
            )

        chk_table = Table(chk_rows, colWidths=[28 * mm, 76 * mm, 12 * mm, 40 * mm, 26 * mm])
        chk_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), cls.STEEL_BG),
                    ("GRID", (0, 0), (-1, -1), 0.5, cls.BORDER_GRAY),
                    ("ALIGN", (2, 0), (4, -1), "CENTER"),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("TOPPADDING", (0, 0), (-1, -1), 3.5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
                    ("LEFTPADDING", (0, 0), (-1, -1), 4),
                ]
            )
        )
        story.append(chk_table)
        story.append(Spacer(1, 4 * mm))

        # -------------------------------------------------------------------
        # Section 5: Observation & Action Ticket Audit Trail
        # -------------------------------------------------------------------
        story.append(
            Paragraph(
                f"5. GATE {gate.gate_number} OBSERVATION & CORRECTIVE ACTION LOG ({len(gate_observations)})",
                style_section,
            )
        )

        obs_rows = [
            [
                cls._p("Ticket No.", style_cell_bold),
                cls._p("SOP Ref", style_cell_bold),
                cls._p("Observation & Corrective Action", style_cell_bold),
                cls._p("Owner / Verifier", style_cell_bold),
                cls._p("Status", style_cell_bold),
            ]
        ]
        for sop_code, item_code, obs in gate_observations:
            owner_name = obs.assigned_to.full_name if obs.assigned_to else "N/A"
            ver_name = obs.verified_by.full_name if obs.verified_by else "Pending"
            desc_block = f"<b>Issue:</b> {escape(obs.issue_description)}"
            if obs.action_plan:
                desc_block += f"<br/><b>Action:</b> {escape(obs.action_plan)}"
            obs_rows.append(
                [
                    cls._p(obs.ticket_number, style_cell_bold),
                    cls._p(f"{sop_code}\n#{item_code}", style_cell),
                    Paragraph(desc_block, style_cell),
                    cls._p(f"Owner: {owner_name}\nVerified: {ver_name}", style_cell),
                    cls._p(obs.status, style_cell_bold),
                ]
            )

        if len(obs_rows) == 1:
            obs_rows.append(
                [
                    cls._p("Zero non-conformances or observation tickets raised during this stage.", style_cell),
                    "",
                    "",
                    "",
                    "",
                ]
            )

        obs_table = Table(obs_rows, colWidths=[26 * mm, 26 * mm, 72 * mm, 38 * mm, 20 * mm])
        obs_table_cmds = [
            ("BACKGROUND", (0, 0), (-1, 0), cls.STEEL_BG),
            ("GRID", (0, 0), (-1, -1), 0.5, cls.BORDER_GRAY),
            ("ALIGN", (4, 0), (4, -1), "CENTER"),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 3.5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
            ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ]
        if len(obs_rows) == 2 and not gate_observations:
            obs_table_cmds.append(("SPAN", (0, 1), (-1, 1)))
        obs_table.setStyle(TableStyle(obs_table_cmds))
        story.append(obs_table)
        story.append(Spacer(1, 5 * mm))

        # -------------------------------------------------------------------
        # Section 6: Cryptographic Integrity & Audit Fingerprint
        # -------------------------------------------------------------------
        story.append(HRFlowable(width="100%", thickness=0.75, color=cls.BORDER_GRAY))
        story.append(Spacer(1, 2 * mm))
        generated_str = datetime.now(timezone.utc).strftime("%d-%b-%Y %H:%M:%S UTC")
        story.append(
            Paragraph(
                f"<b>SYSTEM INTEGRITY FINGERPRINT (SHA-256):</b><br/>{sha256_hash}<br/>"
                f"<font size='7' color='#475569'>Generated on {generated_str} by Uno Minda Enterprise APQP Platform.</font>",
                style_mono,
            )
        )

        # Page Chrome & Optional Draft Watermark
        def _draw_page_chrome(canvas, doc_obj):
            canvas.saveState()
            if not is_officially_approved:
                canvas.saveState()
                canvas.setFillColor(colors.Color(0.85, 0.1, 0.1, alpha=0.12))
                canvas.setFont("Helvetica-Bold", 38)
                canvas.translate(A4[0] / 2.0, A4[1] / 2.0)
                canvas.rotate(38)
                canvas.drawCentredString(0, 0, "DRAFT - PENDING GATE APPROVAL")
                canvas.restoreState()

            canvas.setStrokeColor(cls.BORDER_GRAY)
            canvas.setLineWidth(0.5)
            canvas.line(14 * mm, 13 * mm, A4[0] - 14 * mm, 13 * mm)
            canvas.setFont("Helvetica", 7)
            canvas.setFillColor(colors.HexColor("#475569"))
            canvas.drawString(
                14 * mm,
                9 * mm,
                "Uno Minda Corporate Office: Village Nawada Fatehpur, P.O. Sikanderpur Badda, Manesar, Gurgaon - 122004, India",
            )
            canvas.drawRightString(
                A4[0] - 14 * mm,
                9 * mm,
                f"Page {doc_obj.page}",
            )
            canvas.restoreState()

        doc.build(story, onFirstPage=_draw_page_chrome, onLaterPages=_draw_page_chrome)
        buffer.seek(0)

        status_tag = "APPROVED" if is_officially_approved else "DRAFT"
        filename = (
            f"Gate{gate.gate_number}_{status_tag}_{project.project_code}_{project.model_name}.pdf"
        )
        return buffer, filename
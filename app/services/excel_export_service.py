import io
import uuid
from datetime import date, datetime, timezone
from typing import Dict, List, Optional, Tuple

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.apqp import (
    ChecklistResponse,
    DMPActivity,
    DMPRevision,
    Observation,
    Project,
    ProjectChecklist,
    ProjectGate,
)
from app.services.checklist_service import ChecklistService
from app.services.dashboard_service import DashboardService
from app.services.dmp_service import DMPService, MONTH_ABBR


class UnoMindaExcelStyles:
    """Centralized Uno Minda Kyoraku Ltd / SCS Excel styling palette."""

    CHECKPOINT_COLUMNS: List[Tuple[str, str]] = [
        ("CUSTOMER_INPUT_REQ", "Customer Input Req\n(SOP_0703_F56)"),
        ("TEAM_FEASIBILITY", "Team Feasibility\n(SOP_0703_F57)"),
        ("DESIGN_MFG_REVIEW_SYS", "Design & Mfg Review Sys\n(SOP_0703_F58)"),
        ("DFMEA_SYSTEM", "DFMEA System\n(SOP_0703_F59)"),
        ("DWG_SPEC_SYSTEM", "Dwg & Spec System\n(SOP_0703_F60)"),
        ("DFMEA_SUBSYSTEM", "DFMEA Subsystem\n(SOP_0703_F61)"),
        ("DWG_SPEC_SUBSYSTEM", "Dwg & Spec Subsystem\n(SOP_0703_F62)"),
        ("DVP_R", "DVP&R Proto/DV/PV\n(SOP_0703_F63)"),
        ("PROTO_CONTROL_PLAN", "Proto Control Plan\n(SOP_0703_F64)"),
        ("FINAL_PPAP_RELEASE", "Final PPAP & SOP\n(SOP_0703_F65)"),
    ]

    STATUS_LABELS: Dict[str, str] = {
        "ON_TIME": "On time",
        "IN_PROGRESS": "In progress",
        "DELAYED": "Delayed",
        "POSTPONED": "Postponed",
        "CLOSED_WITH_DELAY": "Closed with delay",
        "NA": "N/A",
        "CLOSED": "Closed",
        "OPEN": "Open",
        "OVERDUE": "Overdue",
    }

    @classmethod
    async def export_master_matrix_xlsx(
        cls, db: AsyncSession, plant_scope: str = "ALL"
    ) -> Tuple[io.BytesIO, str]:
        """
        Exports the Uno Minda Master Matrix Dashboard .xlsx workbook featuring:
          - Executive RAG & Grade KPI summary banner
          - 4 stacked metric rows per project (Status, Open points, Closed, Overdue points)
          - Color-coded checkpoint cells and Grade (A/B/C/D) badges
        """
        matrix = await DashboardService.get_master_matrix(
            db=db, plant_scope=plant_scope, bypass_cache=True
        )

        wb = Workbook()
        ws = wb.active
        ws.title = f"Master_Matrix_{matrix.plant_scope}"
        ws.views.sheetView[0].showGridLines = True

        # Total columns: 13 project meta + 1 Metric label + 10 checkpoints + 5 status counts + 3 score cols = 32
        total_cols = 32

        # -------------------------------------------------------------------
        # Banner & Executive KPI Summary (Rows 1 to 4)
        # -------------------------------------------------------------------
        ws.merge_cells("A1:C2")
        ws["A1"] = "UNO MINDA\nDRIVING THE NEW"
        UnoMindaExcelStyles.style_range(
            ws,
            1,
            1,
            3,
            2,
            font=UnoMindaExcelStyles.BRAND_FONT,
            fill=UnoMindaExcelStyles.BRAND_BLUE_FILL,
            border=UnoMindaExcelStyles.GRID_BORDER,
            alignment=UnoMindaExcelStyles.CENTER,
        )

        ws.merge_cells(start_row=1, start_column=4, end_row=2, end_column=total_cols)
        ws.cell(row=1, column=4).value = (
            f"UNO MINDA KYORAKU LTD / SCS — APQP MASTER MATRIX DASHBOARD "
            f"(Plant Scope: {matrix.plant_scope} | Generated: {matrix.generated_at.strftime('%d-%b-%Y %H:%M UTC')})"
        )
        UnoMindaExcelStyles.style_range(
            ws,
            4,
            1,
            total_cols,
            2,
            font=UnoMindaExcelStyles.TITLE_FONT,
            fill=UnoMindaExcelStyles.DARK_NAVY_FILL,
            border=UnoMindaExcelStyles.GRID_BORDER,
            alignment=UnoMindaExcelStyles.CENTER,
        )
        ws.row_dimensions[1].height = 20
        ws.row_dimensions[2].height = 20

        # Row 3: Portfolio KPI Strip
        kpis = matrix.kpis
        kpi_cells = [
            (1, 3, f"Total Programs: {kpis.total_projects}", UnoMindaExcelStyles.STEEL_HEADER_FILL, UnoMindaExcelStyles.BODY_BOLD_FONT),
            (4, 6, f"Complete (Green): {kpis.rag_complete_green}", UnoMindaExcelStyles.STATUS_FILLS["ON_TIME"], UnoMindaExcelStyles.BODY_BOLD_FONT),
            (7, 9, f"In Progress (Yellow): {kpis.rag_in_progress_yellow}", UnoMindaExcelStyles.STATUS_FILLS["IN_PROGRESS"], UnoMindaExcelStyles.BODY_BOLD_FONT),
            (10, 12, f"Open Issue (Red): {kpis.rag_open_issue_red}", UnoMindaExcelStyles.STATUS_FILLS["DELAYED"], UnoMindaExcelStyles.WHITE_BOLD_FONT),
            (13, 16, f"Grades — A: {kpis.grade_a_count} | B: {kpis.grade_b_count} | C: {kpis.grade_c_count} | D: {kpis.grade_d_count}", UnoMindaExcelStyles.SUBHEADER_FILL, UnoMindaExcelStyles.BODY_BOLD_FONT),
            (17, 22, f"Portfolio Open Points: {kpis.total_open_observations} | Overdue Points: {kpis.total_overdue_observations}", UnoMindaExcelStyles.SUBHEADER_FILL, UnoMindaExcelStyles.BODY_BOLD_FONT),
            (23, total_cols, f"Portfolio Avg Rating: {kpis.average_project_rating:.2f}%", UnoMindaExcelStyles.STEEL_HEADER_FILL, UnoMindaExcelStyles.BODY_BOLD_FONT),
        ]
        for c_start, c_end, text, fill, font in kpi_cells:
            ws.merge_cells(start_row=3, start_column=c_start, end_row=3, end_column=c_end)
            ws.cell(row=3, column=c_start, value=text)
            UnoMindaExcelStyles.style_range(
                ws,
                c_start,
                3,
                c_end,
                3,
                font=font,
                fill=fill,
                border=UnoMindaExcelStyles.GRID_BORDER,
                alignment=UnoMindaExcelStyles.CENTER,
            )
        ws.row_dimensions[3].height = 22

        # Row 4: Status Color Legend
        ws.merge_cells("A4:N4")
        ws["A4"] = "STATUS COLOR LEGEND:"
        UnoMindaExcelStyles.style_range(
            ws,
            1,
            4,
            14,
            4,
            font=UnoMindaExcelStyles.SMALL_BOLD_FONT,
            fill=UnoMindaExcelStyles.SUBHEADER_FILL,
            border=UnoMindaExcelStyles.GRID_BORDER,
            alignment=UnoMindaExcelStyles.RIGHT,
        )
        legend_items = [
            (15, 16, "On time", "ON_TIME", UnoMindaExcelStyles.SMALL_BOLD_FONT),
            (17, 18, "In progress", "IN_PROGRESS", UnoMindaExcelStyles.SMALL_BOLD_FONT),
            (19, 20, "Delayed", "DELAYED", UnoMindaExcelStyles.WHITE_BOLD_FONT),
            (21, 22, "Postponed", "POSTPONED", UnoMindaExcelStyles.SMALL_BOLD_FONT),
            (23, 24, "Closed with delay", "CLOSED_WITH_DELAY", UnoMindaExcelStyles.SMALL_BOLD_FONT),
        ]
        for c1, c2, lbl, status_key, fnt in legend_items:
            ws.merge_cells(start_row=4, start_column=c1, end_row=4, end_column=c2)
            ws.cell(row=4, column=c1, value=lbl)
            UnoMindaExcelStyles.style_range(
                ws,
                c1,
                4,
                c2,
                4,
                font=fnt,
                fill=UnoMindaExcelStyles.STATUS_FILLS[status_key],
                border=UnoMindaExcelStyles.GRID_BORDER,
                alignment=UnoMindaExcelStyles.CENTER,
            )
        ws.merge_cells(start_row=4, start_column=25, end_row=4, end_column=total_cols)
        UnoMindaExcelStyles.style_range(
            ws,
            25,
            4,
            total_cols,
            4,
            fill=UnoMindaExcelStyles.SUBHEADER_FILL,
            border=UnoMindaExcelStyles.GRID_BORDER,
        )
        ws.row_dimensions[4].height = 18

        # -------------------------------------------------------------------
        # Table Column Headers (Row 6)
        # -------------------------------------------------------------------
        header_row = 6
        headers: List[str] = [
            "S.No",
            "Dev Type",
            "Customer",
            "Model",
            "Customer Part No.",
            "UMKL Code",
            "MDS Status",
            "MDS / Microplan Date",
            "Responsible DSN",
            "Minda Product Name",
            "Plant",
            "Current Gate",
            "Category",
            "Metric",
        ]
        headers.extend([col_title for _, col_title in cls.CHECKPOINT_COLUMNS])
        headers.extend(
            [
                "On Time",
                "In Progress",
                "Delayed",
                "Postponed",
                "Closed w/ Delay",
                "Total Points",
                "Project Rating %",
                "Grade",
            ]
        )

        for idx, h_title in enumerate(headers, start=1):
            cell = ws.cell(row=header_row, column=idx, value=h_title)
            cell.font = UnoMindaExcelStyles.HEADER_FONT
            cell.fill = UnoMindaExcelStyles.STEEL_HEADER_FILL
            cell.border = UnoMindaExcelStyles.HEADER_BORDER
            cell.alignment = UnoMindaExcelStyles.CENTER
        ws.row_dimensions[header_row].height = 30

        # -------------------------------------------------------------------
        # Project Blocks (4 Stacked Rows per Project)
        # -------------------------------------------------------------------
        curr_row = 7
        metric_labels = ["Status", "Open points", "Closed", "Overdue points"]

        for proj_row in matrix.rows:
            r0 = curr_row
            r3 = curr_row + 3

            # Merge Project Metadata Columns (1..13) and Right Summary Columns (25..32)
            for col_idx in list(range(1, 14)) + list(range(25, 33)):
                ws.merge_cells(
                    start_row=r0, start_column=col_idx, end_row=r3, end_column=col_idx
                )

            mds_date_str = cls._fmt_date(proj_row.mds_release_date)
            micro_date_str = cls._fmt_date(proj_row.microplan_release_date)
            combined_dates = "\n".join(
                [d for d in (mds_date_str, micro_date_str) if d]
            ) or "N/A"

            meta_values = {
                1: proj_row.serial_no,
                2: proj_row.development_type,
                3: proj_row.customer_name,
                4: proj_row.model_name,
                5: "\n".join(proj_row.customer_part_numbers) or "N/A",
                6: proj_row.umkl_code or "",
                7: proj_row.mds_release_status.replace("_", " "),
                8: combined_dates,
                9: proj_row.responsible_dsn_name,
                10: "\n".join(proj_row.minda_product_names) or "N/A",
                11: proj_row.plant_location,
                12: proj_row.current_gate_label,
                13: proj_row.category,
            }
            for col_idx, val in meta_values.items():
                ws.cell(row=r0, column=col_idx, value=val)

            # Base styling for merged metadata cells
            row_base_fill = (
                PatternFill(fill_type="solid", start_color="FFFBEB", end_color="FFFBEB")
                if proj_row.rag_status == "YELLOW"
                else UnoMindaExcelStyles.PLAN_ROW_FILL
            )
            UnoMindaExcelStyles.style_range(
                ws,
                1,
                r0,
                13,
                r3,
                font=UnoMindaExcelStyles.BODY_BOLD_FONT,
                fill=row_base_fill,
                border=UnoMindaExcelStyles.GRID_BORDER,
                alignment=UnoMindaExcelStyles.CENTER,
            )
            # Highlight Dev Type badge (BTP = Green, FMS = Steel Blue)
            dev_fill = (
                UnoMindaExcelStyles.STATUS_FILLS["ON_TIME"]
                if proj_row.development_type == "BTP"
                else UnoMindaExcelStyles.GANTT_PLAN_FILL
            )
            UnoMindaExcelStyles.style_range(
                ws,
                2,
                r0,
                2,
                r3,
                font=UnoMindaExcelStyles.BODY_BOLD_FONT,
                fill=dev_fill,
                border=UnoMindaExcelStyles.GRID_BORDER,
                alignment=UnoMindaExcelStyles.CENTER,
            )

            # Column 14: Stacked Metric Sub-Row Labels
            for offset, m_label in enumerate(metric_labels):
                c = ws.cell(row=r0 + offset, column=14, value=m_label)
                c.font = UnoMindaExcelStyles.SMALL_BOLD_FONT
                c.fill = UnoMindaExcelStyles.STEEL_HEADER_FILL
                c.border = UnoMindaExcelStyles.GRID_BORDER
                c.alignment = UnoMindaExcelStyles.LEFT

            # Columns 15..24: Checkpoint Cells
            cp_by_key = {cp.checkpoint_key: cp for cp in proj_row.checkpoints}
            for cp_idx, (cp_key, _) in enumerate(cls.CHECKPOINT_COLUMNS):
                col_i = 15 + cp_idx
                cp = cp_by_key.get(cp_key)

                if cp:
                    raw_status = cp.status
                    display_status = cls.STATUS_LABELS.get(raw_status, raw_status)
                    status_fill = UnoMindaExcelStyles.STATUS_FILLS.get(
                        raw_status, UnoMindaExcelStyles.PLAN_ROW_FILL
                    )
                    status_font = (
                        UnoMindaExcelStyles.WHITE_BOLD_FONT
                        if raw_status == "DELAYED"
                        else UnoMindaExcelStyles.SMALL_BOLD_FONT
                    )

                    c_status = ws.cell(row=r0, column=col_i, value=display_status)
                    c_status.fill = status_fill
                    c_status.font = status_font
                    c_status.border = UnoMindaExcelStyles.GRID_BORDER
                    c_status.alignment = UnoMindaExcelStyles.CENTER

                    c_open = ws.cell(row=r0 + 1, column=col_i, value=cp.open_points)
                    c_open.font = UnoMindaExcelStyles.SMALL_FONT
                    c_open.fill = (
                        UnoMindaExcelStyles.MILESTONE_STAR_FILL
                        if cp.open_points > 0
                        else UnoMindaExcelStyles.PLAN_ROW_FILL
                    )
                    c_open.border = UnoMindaExcelStyles.GRID_BORDER
                    c_open.alignment = UnoMindaExcelStyles.CENTER

                    c_closed = ws.cell(row=r0 + 2, column=col_i, value=cp.closed_points)
                    c_closed.font = UnoMindaExcelStyles.SMALL_FONT
                    c_closed.fill = UnoMindaExcelStyles.PLAN_ROW_FILL
                    c_closed.border = UnoMindaExcelStyles.GRID_BORDER
                    c_closed.alignment = UnoMindaExcelStyles.CENTER

                    c_overdue = ws.cell(row=r0 + 3, column=col_i, value=cp.overdue_points)
                    c_overdue.font = (
                        UnoMindaExcelStyles.WHITE_BOLD_FONT
                        if cp.overdue_points > 0
                        else UnoMindaExcelStyles.SMALL_FONT
                    )
                    c_overdue.fill = (
                        UnoMindaExcelStyles.STATUS_FILLS["OVERDUE"]
                        if cp.overdue_points > 0
                        else UnoMindaExcelStyles.PLAN_ROW_FILL
                    )
                    c_overdue.border = UnoMindaExcelStyles.GRID_BORDER
                    c_overdue.alignment = UnoMindaExcelStyles.CENTER
                else:
                    UnoMindaExcelStyles.style_range(
                        ws,
                        col_i,
                        r0,
                        col_i,
                        r3,
                        font=UnoMindaExcelStyles.SMALL_FONT,
                        fill=UnoMindaExcelStyles.PLAN_ROW_FILL,
                        border=UnoMindaExcelStyles.GRID_BORDER,
                        alignment=UnoMindaExcelStyles.CENTER,
                    )

            # Columns 25..31: Right Summary Counters & Project Rating %
            summary_vals = {
                25: proj_row.on_time_count,
                26: proj_row.in_progress_count,
                27: proj_row.delayed_count,
                28: proj_row.postponed_count,
                29: proj_row.closed_with_delay_count,
                30: proj_row.total_points,
                31: f"{proj_row.project_rating:.2f}%",
            }
            for col_idx, val in summary_vals.items():
                ws.cell(row=r0, column=col_idx, value=val)

            UnoMindaExcelStyles.style_range(
                ws,
                25,
                r0,
                31,
                r3,
                font=UnoMindaExcelStyles.BODY_BOLD_FONT,
                fill=UnoMindaExcelStyles.ACTUAL_ROW_FILL,
                border=UnoMindaExcelStyles.GRID_BORDER,
                alignment=UnoMindaExcelStyles.CENTER,
            )

            # Column 32: Grade Badge (A=Green, B=Purple, C/D=Red)
            grade_val = proj_row.project_grade
            ws.cell(row=r0, column=32, value=grade_val)
            grade_fill = UnoMindaExcelStyles.GRADE_FILLS.get(
                grade_val, UnoMindaExcelStyles.GRADE_FILLS["D"]
            )
            UnoMindaExcelStyles.style_range(
                ws,
                32,
                r0,
                32,
                r3,
                font=Font(name=UnoMindaExcelStyles.FONT_FAMILY, size=14, bold=True, color="FFFFFF"),
                fill=grade_fill,
                border=UnoMindaExcelStyles.GRID_BORDER,
                alignment=UnoMindaExcelStyles.CENTER,
            )

            for offset in range(4):
                ws.row_dimensions[r0 + offset].height = 17
            curr_row += 4

        # Column Widths & Print Layout
        col_widths = {
            1: 6,
            2: 9,
            3: 13,
            4: 12,
            5: 20,
            6: 18,
            7: 13,
            8: 15,
            9: 16,
            10: 22,
            11: 9,
            12: 12,
            13: 10,
            14: 15,
        }
        for c_idx, width in col_widths.items():
            ws.column_dimensions[get_column_letter(c_idx)].width = width
        for c_idx in range(15, 25):
            ws.column_dimensions[get_column_letter(c_idx)].width = 16
        for c_idx in range(25, 32):
            ws.column_dimensions[get_column_letter(c_idx)].width = 12
        ws.column_dimensions[get_column_letter(32)].width = 10

        ws.freeze_panes = "O7"
        ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
        ws.page_setup.paperSize = ws.PAPERSIZE_A3
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0

        stream = io.BytesIO()
        wb.save(stream)
        stream.seek(0)

        filename = f"UnoMinda_Master_Matrix_{matrix.plant_scope}_{datetime.now(timezone.utc).strftime('%Y%m%d')}.xlsx"
        return stream, filename

    @classmethod
    async def export_checklist_xlsx(
        cls, db: AsyncSession, checklist_id: uuid.UUID
    ) -> Tuple[io.BytesIO, str]:
        """
        Exports a Quality Checksheet .xlsx workbook with two tabs:
          - Tab 1 ('Checksheet'): S.N., Review Topic / Question, color-coded Status, MOM notes
          - Tab 2 ('Observations_Action_Log'): Linked OBS-YYYY-XXXX corrective action tickets
        """
        stmt = (
            select(ProjectChecklist)
            .options(
                selectinload(ProjectChecklist.project),
                selectinload(ProjectChecklist.gate),
                selectinload(ProjectChecklist.responses).selectinload(
                    ChecklistResponse.reviewed_by
                ),
                selectinload(ProjectChecklist.responses)
                .selectinload(ChecklistResponse.observations)
                .selectinload(Observation.assigned_to),
                selectinload(ProjectChecklist.responses)
                .selectinload(ChecklistResponse.observations)
                .selectinload(Observation.raised_by),
                selectinload(ProjectChecklist.responses)
                .selectinload(ChecklistResponse.observations)
                .selectinload(Observation.verified_by),
            )
            .where(ProjectChecklist.id == checklist_id)
        )
        checklist = (await db.execute(stmt)).scalar_one()
        project = checklist.project
        gate = checklist.gate
        counts = ChecklistService.compute_checklist_counts(checklist)

        wb = Workbook()

        # -------------------------------------------------------------------
        # Tab 1: Quality Checksheet
        # -------------------------------------------------------------------
        ws = wb.active
        ws.title = "Checksheet"
        ws.views.sheetView[0].showGridLines = True

        ws.merge_cells("A1:B2")
        ws["A1"] = "UNO MINDA\nDRIVING THE NEW"
        UnoMindaExcelStyles.style_range(
            ws,
            1,
            1,
            2,
            2,
            font=UnoMindaExcelStyles.BRAND_FONT,
            fill=UnoMindaExcelStyles.BRAND_BLUE_FILL,
            border=UnoMindaExcelStyles.GRID_BORDER,
            alignment=UnoMindaExcelStyles.CENTER,
        )

        ws.merge_cells("C1:F2")
        ws["C1"] = f"{checklist.title.upper()} ({checklist.sop_code})"
        UnoMindaExcelStyles.style_range(
            ws,
            3,
            1,
            6,
            2,
            font=UnoMindaExcelStyles.TITLE_FONT,
            fill=UnoMindaExcelStyles.DARK_NAVY_FILL,
            border=UnoMindaExcelStyles.GRID_BORDER,
            alignment=UnoMindaExcelStyles.CENTER,
        )
        ws.row_dimensions[1].height = 20
        ws.row_dimensions[2].height = 20

        # Metadata Strip (Rows 4 & 5)
        meta_headers = [
            "Project / Program",
            "Customer Part No.",
            "Gate Stage",
            "Rev No. & Review Date",
            "Checksheet Status",
            "Metrics (Closed / Open / Overdue / N/A)",
        ]
        meta_vals = [
            f"{project.project_code} — {project.customer_name} {project.model_name} ({project.plant_location})",
            checklist.part_number_ref or ", ".join(project.customer_part_numbers or ["N/A"]),
            f"Gate {gate.gate_number} — {gate.gate_name}",
            f"Rev {checklist.rev_no} | {cls._fmt_date(checklist.review_date) or 'Pending'}",
            cls.STATUS_LABELS.get(checklist.status, checklist.status),
            f"Closed: {counts['closed_count']} | Open: {counts['open_count']} | Overdue: {counts['overdue_count']} | N/A: {counts['na_count']}",
        ]
        for col_i, (mh, mv) in enumerate(zip(meta_headers, meta_vals), start=1):
            h_cell = ws.cell(row=4, column=col_i, value=mh)
            h_cell.font = UnoMindaExcelStyles.SMALL_BOLD_FONT
            h_cell.fill = UnoMindaExcelStyles.STEEL_HEADER_FILL
            h_cell.border = UnoMindaExcelStyles.GRID_BORDER
            h_cell.alignment = UnoMindaExcelStyles.CENTER

            v_cell = ws.cell(row=5, column=col_i, value=mv)
            v_cell.font = UnoMindaExcelStyles.BODY_BOLD_FONT
            v_cell.fill = UnoMindaExcelStyles.PLAN_ROW_FILL
            v_cell.border = UnoMindaExcelStyles.GRID_BORDER
            v_cell.alignment = UnoMindaExcelStyles.CENTER

        ws.row_dimensions[4].height = 18
        ws.row_dimensions[5].height = 24

        # Checksheet Table Headers (Row 7)
        q_headers = [
            "S.N.",
            "Review Topic / Question",
            "Status",
            "MOM (Minutes of Meeting)",
            "Observation Ticket(s)",
            "Reviewed By",
        ]
        for col_i, qh in enumerate(q_headers, start=1):
            c = ws.cell(row=7, column=col_i, value=qh)
            c.font = UnoMindaExcelStyles.HEADER_FONT
            c.fill = UnoMindaExcelStyles.STEEL_HEADER_FILL
            c.border = UnoMindaExcelStyles.HEADER_BORDER
            c.alignment = UnoMindaExcelStyles.CENTER
        ws.row_dimensions[7].height = 24

        today = datetime.now(timezone.utc).date()
        all_observations: List[Tuple[str, Observation]] = []
        r_idx = 8

        for resp in sorted(checklist.responses, key=lambda x: x.sort_order):
            has_overdue = resp.status == "OVERDUE" or any(
                o.status == "OVERDUE" or (o.status == "OPEN" and o.target_date < today)
                for o in (resp.observations or [])
            )
            effective_status = (
                "OVERDUE"
                if (resp.status not in ("CLOSED", "NA") and has_overdue)
                else resp.status
            )

            ticket_codes = []
            for obs in sorted(resp.observations or [], key=lambda o: o.created_at):
                ticket_codes.append(f"{obs.ticket_number} [{obs.status}]")
                all_observations.append((resp.item_code, obs))

            ws.cell(row=r_idx, column=1, value=resp.item_code)
            ws.cell(row=r_idx, column=2, value=resp.question_text)
            ws.cell(
                row=r_idx,
                column=3,
                value=cls.STATUS_LABELS.get(effective_status, effective_status),
            )
            ws.cell(row=r_idx, column=4, value=resp.mom_notes or "")
            ws.cell(row=r_idx, column=5, value=", ".join(ticket_codes) if ticket_codes else "-")
            ws.cell(
                row=r_idx,
                column=6,
                value=resp.reviewed_by.full_name if resp.reviewed_by else "Pending",
            )

            UnoMindaExcelStyles.style_range(
                ws,
                1,
                r_idx,
                6,
                r_idx,
                font=UnoMindaExcelStyles.BODY_FONT,
                fill=UnoMindaExcelStyles.PLAN_ROW_FILL,
                border=UnoMindaExcelStyles.GRID_BORDER,
                alignment=UnoMindaExcelStyles.CENTER,
            )
            ws.cell(row=r_idx, column=2).alignment = UnoMindaExcelStyles.LEFT
            ws.cell(row=r_idx, column=4).alignment = UnoMindaExcelStyles.LEFT

            # Color-coded Status cell (Closed=Green, Open=Yellow, Overdue=Red)
            st_cell = ws.cell(row=r_idx, column=3)
            st_cell.fill = UnoMindaExcelStyles.STATUS_FILLS.get(
                effective_status, UnoMindaExcelStyles.PLAN_ROW_FILL
            )
            st_cell.font = (
                UnoMindaExcelStyles.WHITE_BOLD_FONT
                if effective_status == "OVERDUE"
                else UnoMindaExcelStyles.BODY_BOLD_FONT
            )

            # Dynamic row height for long questions
            approx_lines = max(1, (len(resp.question_text) // 75) + 1)
            ws.row_dimensions[r_idx].height = max(22, approx_lines * 15)
            r_idx += 1

        ws.column_dimensions["A"].width = 8
        ws.column_dimensions["B"].width = 68
        ws.column_dimensions["C"].width = 14
        ws.column_dimensions["D"].width = 36
        ws.column_dimensions["E"].width = 22
        ws.column_dimensions["F"].width = 20
        ws.freeze_panes = "A8"

        # -------------------------------------------------------------------
        # Tab 2: Linked Observation & Action Log
        # -------------------------------------------------------------------
        ws_obs = wb.create_sheet(title="Observations_Action_Log")
        ws_obs.views.sheetView[0].showGridLines = True

        obs_headers = [
            "Ticket No.",
            "Item #",
            "Issue Description",
            "Corrective Action Plan",
            "Assigned To",
            "Raised By",
            "Target Date",
            "Status",
            "Verified By",
            "Closed Date",
            "Closure Remarks / Evidence",
        ]
        for col_i, oh in enumerate(obs_headers, start=1):
            c = ws_obs.cell(row=1, column=col_i, value=oh)
            c.font = UnoMindaExcelStyles.HEADER_FONT
            c.fill = UnoMindaExcelStyles.STEEL_HEADER_FILL
            c.border = UnoMindaExcelStyles.HEADER_BORDER
            c.alignment = UnoMindaExcelStyles.CENTER
        ws_obs.row_dimensions[1].height = 24

        obs_row = 2
        for item_code, obs in all_observations:
            eff_obs_status = (
                "OVERDUE"
                if (obs.status == "OPEN" and obs.target_date < today)
                else obs.status
            )
            remarks_combined = " | ".join(
                [x for x in (obs.closure_remarks, obs.evidence_url) if x]
            )
            vals = [
                obs.ticket_number,
                item_code,
                obs.issue_description,
                obs.action_plan or "",
                obs.assigned_to.full_name if obs.assigned_to else "",
                obs.raised_by.full_name if obs.raised_by else "",
                cls._fmt_date(obs.target_date),
                eff_obs_status,
                obs.verified_by.full_name if obs.verified_by else "Pending",
                obs.closed_at.strftime("%d.%m.%Y") if obs.closed_at else "",
                remarks_combined,
            ]
            for col_i, val in enumerate(vals, start=1):
                c = ws_obs.cell(row=obs_row, column=col_i, value=val)
                c.font = UnoMindaExcelStyles.BODY_FONT
                c.border = UnoMindaExcelStyles.GRID_BORDER
                c.alignment = (
                    UnoMindaExcelStyles.LEFT
                    if col_i in (3, 4, 11)
                    else UnoMindaExcelStyles.CENTER
                )

            st_c = ws_obs.cell(row=obs_row, column=8)
            st_c.fill = UnoMindaExcelStyles.STATUS_FILLS.get(
                eff_obs_status, UnoMindaExcelStyles.PLAN_ROW_FILL
            )
            st_c.font = (
                UnoMindaExcelStyles.WHITE_BOLD_FONT
                if eff_obs_status == "OVERDUE"
                else UnoMindaExcelStyles.BODY_BOLD_FONT
            )
            ws_obs.row_dimensions[obs_row].height = 24
            obs_row += 1

        obs_widths = [16, 9, 38, 38, 18, 18, 13, 12, 18, 13, 32]
        for idx, w in enumerate(obs_widths, start=1):
            ws_obs.column_dimensions[get_column_letter(idx)].width = w

        stream = io.BytesIO()
        wb.save(stream)
        stream.seek(0)

        filename = f"{checklist.sop_code}_{project.project_code}_{project.model_name}.xlsx"
        return stream, filename

    # Fonts
    FONT_FAMILY = "Calibri"
    TITLE_FONT = Font(name=FONT_FAMILY, size=14, bold=True, color="FFFFFF")
    BRAND_FONT = Font(name=FONT_FAMILY, size=13, bold=True, color="FFFFFF")
    SUBTITLE_FONT = Font(name=FONT_FAMILY, size=9, italic=True, color="E2E8F0")
    HEADER_FONT = Font(name=FONT_FAMILY, size=9, bold=True, color="0F172A")
    HEADER_WHITE_FONT = Font(name=FONT_FAMILY, size=9, bold=True, color="FFFFFF")
    GATE_BANNER_FONT = Font(name=FONT_FAMILY, size=10, bold=True, color="0F172A")
    BODY_FONT = Font(name=FONT_FAMILY, size=9, bold=False, color="0F172A")
    BODY_BOLD_FONT = Font(name=FONT_FAMILY, size=9, bold=True, color="0F172A")
    SMALL_FONT = Font(name=FONT_FAMILY, size=8, bold=False, color="334155")
    SMALL_BOLD_FONT = Font(name=FONT_FAMILY, size=8, bold=True, color="0F172A")
    WHITE_BOLD_FONT = Font(name=FONT_FAMILY, size=9, bold=True, color="FFFFFF")

    # Fills
    BRAND_BLUE_FILL = PatternFill(fill_type="solid", start_color="0056B3", end_color="0056B3")
    DARK_NAVY_FILL = PatternFill(fill_type="solid", start_color="1B365D", end_color="1B365D")
    STEEL_HEADER_FILL = PatternFill(fill_type="solid", start_color="D9E1F2", end_color="D9E1F2")
    SUBHEADER_FILL = PatternFill(fill_type="solid", start_color="EDF2F7", end_color="EDF2F7")
    GATE_BANNER_FILL = PatternFill(fill_type="solid", start_color="BFBFBF", end_color="BFBFBF")
    MILESTONE_ROW_FILL = PatternFill(fill_type="solid", start_color="E2E8F0", end_color="E2E8F0")
    PLAN_ROW_FILL = PatternFill(fill_type="solid", start_color="FFFFFF", end_color="FFFFFF")
    ACTUAL_ROW_FILL = PatternFill(fill_type="solid", start_color="F8FAFC", end_color="F8FAFC")

    # Gantt Bar & Status Fills
    GANTT_PLAN_FILL = PatternFill(fill_type="solid", start_color="DBEAFE", end_color="DBEAFE")
    GANTT_ACTUAL_OK_FILL = PatternFill(fill_type="solid", start_color="DCFCE7", end_color="DCFCE7")
    GANTT_ACTUAL_DELAY_FILL = PatternFill(fill_type="solid", start_color="FEE2E2", end_color="FEE2E2")
    MILESTONE_STAR_FILL = PatternFill(fill_type="solid", start_color="FEF3C7", end_color="FEF3C7")

    STATUS_FILLS: Dict[str, PatternFill] = {
        "ON_TIME": PatternFill(fill_type="solid", start_color="92D050", end_color="92D050"),
        "CLOSED": PatternFill(fill_type="solid", start_color="92D050", end_color="92D050"),
        "COMPLETED": PatternFill(fill_type="solid", start_color="92D050", end_color="92D050"),
        "IN_PROGRESS": PatternFill(fill_type="solid", start_color="FFFF00", end_color="FFFF00"),
        "OPEN": PatternFill(fill_type="solid", start_color="FFFF00", end_color="FFFF00"),
        "DELAYED": PatternFill(fill_type="solid", start_color="FF0000", end_color="FF0000"),
        "OVERDUE": PatternFill(fill_type="solid", start_color="FF0000", end_color="FF0000"),
        "POSTPONED": PatternFill(fill_type="solid", start_color="D9D9D9", end_color="D9D9D9"),
        "CLOSED_WITH_DELAY": PatternFill(fill_type="solid", start_color="E2EFDA", end_color="E2EFDA"),
        "NA": PatternFill(fill_type="solid", start_color="F1F5F9", end_color="F1F5F9"),
        "NOT_STARTED": PatternFill(fill_type="solid", start_color="FFFFFF", end_color="FFFFFF"),
    }

    GRADE_FILLS: Dict[str, PatternFill] = {
        "A": PatternFill(fill_type="solid", start_color="00B050", end_color="00B050"),
        "B": PatternFill(fill_type="solid", start_color="7030A0", end_color="7030A0"),
        "C": PatternFill(fill_type="solid", start_color="FF0000", end_color="FF0000"),
        "D": PatternFill(fill_type="solid", start_color="C00000", end_color="C00000"),
    }

    # Borders
    THIN_SIDE = Side(border_style="thin", color="808080")
    MED_SIDE = Side(border_style="medium", color="1E293B")
    DOTTED_SIDE = Side(border_style="dotted", color="CBD5E1")

    GRID_BORDER = Border(
        left=THIN_SIDE, right=THIN_SIDE, top=THIN_SIDE, bottom=THIN_SIDE
    )
    PLAN_TOP_BORDER = Border(
        left=THIN_SIDE, right=THIN_SIDE, top=THIN_SIDE, bottom=DOTTED_SIDE
    )
    ACTUAL_BOTTOM_BORDER = Border(
        left=THIN_SIDE, right=THIN_SIDE, top=DOTTED_SIDE, bottom=THIN_SIDE
    )
    HEADER_BORDER = Border(
        left=THIN_SIDE, right=THIN_SIDE, top=MED_SIDE, bottom=MED_SIDE
    )

    # Alignments
    CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)
    LEFT = Alignment(horizontal="left", vertical="center", wrap_text=True)
    RIGHT = Alignment(horizontal="right", vertical="center", wrap_text=True)

    @classmethod
    def style_range(
        cls,
        ws,
        min_col: int,
        min_row: int,
        max_col: int,
        max_row: int,
        font: Optional[Font] = None,
        fill: Optional[PatternFill] = None,
        border: Optional[Border] = None,
        alignment: Optional[Alignment] = None,
    ) -> None:
        for row in range(min_row, max_row + 1):
            for col in range(min_col, max_col + 1):
                cell = ws.cell(row=row, column=col)
                if font:
                    cell.font = font
                if fill:
                    cell.fill = fill
                if border:
                    cell.border = border
                if alignment:
                    cell.alignment = alignment


class ExcelExportService:
    """Generates formatted Uno Minda APQP .xlsx workbooks in memory."""

    @staticmethod
    def _fmt_date(val: Optional[date]) -> str:
        return val.strftime("%d.%m.%Y") if val else ""

    @staticmethod
    def _build_timeline_months(
        project: Project,
    ) -> List[Tuple[int, int, str]]:
        """
        Computes an ordered list of (year, month, 'Mon-YY') tuples spanning
        all project activities, milestones, and release dates (minimum 12 months).
        """
        candidate_dates: List[date] = []
        if project.mds_release_date:
            candidate_dates.append(project.mds_release_date)
        if project.microplan_release_date:
            candidate_dates.append(project.microplan_release_date)

        for ms in project.milestones:
            if ms.plan_date:
                candidate_dates.append(ms.plan_date)
            if ms.actual_date:
                candidate_dates.append(ms.actual_date)

        for gate in project.gates:
            for act in gate.activities:
                for d in (
                    act.plan_start_date,
                    act.plan_end_date,
                    act.actual_start_date,
                    act.actual_end_date,
                ):
                    if d:
                        candidate_dates.append(d)

        today = datetime.now(timezone.utc).date()
        min_d = min(candidate_dates) if candidate_dates else today
        max_d = max(candidate_dates) if candidate_dates else today

        # Start 1 month prior to earliest activity for visual breathing room
        start_year, start_month = min_d.year, min_d.month - 1
        if start_month < 1:
            start_month = 12
            start_year -= 1

        end_year, end_month = max_d.year, max_d.month + 1
        if end_month > 12:
            end_month = 1
            end_year += 1

        months: List[Tuple[int, int, str]] = []
        y, m = start_year, start_month
        while (y, m) <= (end_year, end_month) or len(months) < 12:
            months.append((y, m, f"{MONTH_ABBRR[m]}-{str(y)[-2:]}"))
            m += 1
            if m > 12:
                m = 1
                y += 1
            if len(months) >= 24:
                break

        return months

    @classmethod
    async def export_project_dmp_xlsx(
        cls, db: AsyncSession, project_id: uuid.UUID
    ) -> Tuple[io.BytesIO, str]:
        """
        Exports a project's Design Micro Plan (DMP) matching the official Uno Minda
        dual-row (PLAN vs. ACTUAL) W1-W4 Gantt sheet layout.
        """
        stmt = (
            select(Project)
            .options(
                selectinload(Project.responsible_dsn),
                selectinload(Project.gates)
                .selectinload(ProjectGate.activities)
                .selectinload(DMPActivity.owner),
                selectinload(Project.milestones),
                selectinload(Project.dmp_revisions).selectinload(DMPRevision.prepared_by),
                selectinload(Project.dmp_revisions).selectinload(DMPRevision.verified_by),
                selectinload(Project.dmp_revisions).selectinload(DMPRevision.approved_by),
            )
            .where(Project.id == project_id)
        )
        project = (await db.execute(stmt)).scalar_one()

        wb = Workbook()
        ws = wb.active
        ws.title = f"DMP_{project.model_name[:20]}"
        ws.views.sheetView[0].showGridLines = True

        months = cls._build_timeline_months(project)
        # Fixed cols: A=S.NO, B=ACTIVITIES, C=PLAN/ACTUAL, D=START DATE, E=END DATE, F=APQP S.NO
        first_week_col = 7  # Column G
        last_week_col = first_week_col + (len(months) * 4) - 1
        remarks_col = last_week_col + 1

        # Map 'YYYY-MM-Wn' -> Excel column index
        week_col_map: Dict[str, int] = {}
        col_cursor = first_week_col
        for y, m, _ in months:
            for w in range(1, 5):
                week_col_map[f"{y:04d}-{m:02d}-W{w}"] = col_cursor
                col_cursor += 1

        # -------------------------------------------------------------------
        # Top Header Block (Rows 1 to 6)
        # -------------------------------------------------------------------
        ws.merge_cells("A1:B3")
        ws["A1"] = "UNO MINDA\nDRIVING THE NEW"
        UnoMindaExcelStyles.style_range(
            ws,
            1,
            1,
            2,
            3,
            font=UnoMindaExcelStyles.BRAND_FONT,
            fill=UnoMindaExcelStyles.BRAND_BLUE_FILL,
            border=UnoMindaExcelStyles.GRID_BORDER,
            alignment=UnoMindaExcelStyles.CENTER,
        )

        title_end_col = max(14, remarks_col - 12)
        ws.merge_cells(start_row=1, start_column=3, end_row=3, end_column=title_end_col)
        ws.cell(row=1, column=3).value = (
            f"DESIGN MICROPLAN — {project.customer_name} {project.model_name} "
            f"({project.project_code} | Plant: {project.plant_location} | {project.development_type})"
        )
        UnoMindaExcelStyles.style_range(
            ws,
            3,
            1,
            title_end_col,
            3,
            font=UnoMindaExcelStyles.TITLE_FONT,
            fill=UnoMindaExcelStyles.DARK_NAVY_FILL,
            border=UnoMindaExcelStyles.GRID_BORDER,
            alignment=UnoMindaExcelStyles.CENTER,
        )

        # Revision History Mini-Table (4 columns before Sign-off block)
        sign_start_col = remarks_col - 5
        rev_start_col = max(title_end_col + 1, sign_start_col - 6)
        rev_headers = ["S.N", "REVISION", "DATE", "SIGN"]
        revs = list(project.dmp_revisions)[:3]
        for r_idx in range(3):
            row_num = r_idx + 1
            rev_obj = revs[r_idx] if r_idx < len(revs) else None
            vals = (
                [
                    rev_obj.revision_number,
                    rev_obj.revision_note,
                    cls._fmt_date(rev_obj.revision_date),
                    rev_obj.prepared_by.full_name[:12] if rev_obj.prepared_by else "",
                ]
                if rev_obj
                else ["", "", "", ""]
            )
            for offset, val in enumerate(vals):
                c = ws.cell(row=row_num, column=rev_start_col + offset, value=val)
                c.font = UnoMindaExcelStyles.SMALL_FONT
                c.border = UnoMindaExcelStyles.GRID_BORDER
                c.alignment = UnoMindaExcelStyles.CENTER

        for offset, h_text in enumerate(rev_headers):
            c = ws.cell(row=4, column=rev_start_col + offset, value=h_text)
            c.font = UnoMindaExcelStyles.SMALL_BOLD_FONT
            c.fill = UnoMindaExcelStyles.STEEL_HEADER_FILL
            c.border = UnoMindaExcelStyles.GRID_BORDER
            c.alignment = UnoMindaExcelStyles.CENTER

        # Prepared By / Verified By / Approved By Block (Right-top corner)
        latest_rev = revs[0] if revs else None
        prep_name = (
            latest_rev.prepared_by.full_name
            if latest_rev and latest_rev.prepared_by
            else project.responsible_dsn.full_name
        )
        ver_name = (
            latest_rev.verified_by.full_name
            if latest_rev and latest_rev.verified_by
            else "PENDING"
        )
        app_name = (
            latest_rev.approved_by.full_name
            if latest_rev and latest_rev.approved_by
            else "PENDING"
        )
        rev_dt_str = (
            cls._fmt_date(latest_rev.revision_date)
            if latest_rev
            else cls._fmt_date(project.microplan_release_date)
        )

        sign_blocks = [
            ("PREPARED BY", prep_name, rev_dt_str),
            ("VERIFIED BY", ver_name, rev_dt_str if ver_name != "PENDING" else ""),
            ("APPROVED BY", app_name, rev_dt_str if app_name != "PENDING" else ""),
        ]
        # Row labels column
        ws.cell(row=1, column=sign_start_col, value="STAGE").font = UnoMindaExcelStyles.SMALL_BOLD_FONT
        ws.cell(row=2, column=sign_start_col, value="SIGN").font = UnoMindaExcelStyles.SMALL_BOLD_FONT
        ws.cell(row=3, column=sign_start_col, value="NAME").font = UnoMindaExcelStyles.SMALL_BOLD_FONT
        ws.cell(row=4, column=sign_start_col, value="DATE").font = UnoMindaExcelStyles.SMALL_BOLD_FONT
        UnoMindaExcelStyles.style_range(
            ws,
            sign_start_col,
            1,
            sign_start_col,
            4,
            font=UnoMindaExcelStyles.SMALL_BOLD_FONT,
            fill=UnoMindaExcelStyles.STEEL_HEADER_FILL,
            border=UnoMindaExcelStyles.GRID_BORDER,
            alignment=UnoMindaExcelStyles.CENTER,
        )

        for idx, (label, person_name, dt_val) in enumerate(sign_blocks):
            c1 = sign_start_col + 1 + (idx * 2)
            c2 = min(remarks_col, c1 + 1)
            if c2 > c1:
                ws.merge_cells(start_row=1, start_column=c1, end_row=1, end_column=c2)
                ws.merge_cells(start_row=2, start_column=c1, end_row=2, end_column=c2)
                ws.merge_cells(start_row=3, start_column=c1, end_row=3, end_column=c2)
                ws.merge_cells(start_row=4, start_column=c1, end_row=4, end_column=c2)

            ws.cell(row=1, column=c1, value=label)
            ws.cell(row=2, column=c1, value=f"/s/ {person_name}" if person_name != "PENDING" else "")
            ws.cell(row=3, column=c1, value=person_name)
            ws.cell(row=4, column=c1, value=dt_val)

            UnoMindaExcelStyles.style_range(
                ws,
                c1,
                1,
                c2,
                1,
                font=UnoMindaExcelStyles.SMALL_BOLD_FONT,
                fill=UnoMindaExcelStyles.STEEL_HEADER_FILL,
                border=UnoMindaExcelStyles.GRID_BORDER,
                alignment=UnoMindaExcelStyles.CENTER,
            )
            UnoMindaExcelStyles.style_range(
                ws,
                c1,
                2,
                c2,
                4,
                font=UnoMindaExcelStyles.SMALL_FONT,
                fill=UnoMindaExcelStyles.PLAN_ROW_FILL,
                border=UnoMindaExcelStyles.GRID_BORDER,
                alignment=UnoMindaExcelStyles.CENTER,
            )

        # Product Metadata Sub-Header (Rows 5 & 6)
        ws.merge_cells("A5:B5")
        ws["A5"] = "CUSTOMER PRODUCT NO."
        ws.merge_cells("A6:B6")
        ws["A6"] = "\n".join(project.customer_part_numbers or ["N/A"])

        cust_prod_end = min(14, max(8, remarks_col // 2))
        ws.merge_cells(start_row=5, start_column=3, end_row=5, end_column=cust_prod_end)
        ws.cell(row=5, column=3, value="CUST. PRODUCT NAME")
        ws.merge_cells(start_row=6, start_column=3, end_row=6, end_column=cust_prod_end)
        ws.cell(
            row=6,
            column=3,
            value=", ".join(project.customer_product_names or ["N/A"]),
        )

        ws.merge_cells(
            start_row=5, start_column=cust_prod_end + 1, end_row=5, end_column=remarks_col
        )
        ws.cell(row=5, column=cust_prod_end + 1, value="MINDA PRODUCT NAME")
        ws.merge_cells(
            start_row=6, start_column=cust_prod_end + 1, end_row=6, end_column=remarks_col
        )
        ws.cell(
            row=6,
            column=cust_prod_end + 1,
            value=", ".join(project.minda_product_names or ["N/A"]),
        )

        UnoMindaExcelStyles.style_range(
            ws,
            1,
            5,
            remarks_col,
            5,
            font=UnoMindaExcelStyles.HEADER_FONT,
            fill=UnoMindaExcelStyles.STEEL_HEADER_FILL,
            border=UnoMindaExcelStyles.GRID_BORDER,
            alignment=UnoMindaExcelStyles.CENTER,
        )
        UnoMindaExcelStyles.style_range(
            ws,
            1,
            6,
            remarks_col,
            6,
            font=UnoMindaExcelStyles.BODY_BOLD_FONT,
            fill=UnoMindaExcelStyles.PLAN_ROW_FILL,
            border=UnoMindaExcelStyles.GRID_BORDER,
            alignment=UnoMindaExcelStyles.CENTER,
        )
        ws.row_dimensions[6].height = 28

        # -------------------------------------------------------------------
        # Gantt Table Column Headers (Rows 7 & 8)
        # -------------------------------------------------------------------
        fixed_headers = [
            (1, "S.NO"),
            (2, "ACTIVITIES"),
            (3, "TRACK"),
            (4, "START DATE"),
            (5, "END DATE"),
            (6, "APQP S.NO"),
        ]
        for col_idx, label in fixed_headers:
            ws.merge_cells(start_row=7, start_column=col_idx, end_row=8, end_column=col_idx)
            ws.cell(row=7, column=col_idx, value=label)

        # Month headers (Row 7) & W1..W4 headers (Row 8)
        m_col = first_week_col
        for _, _, m_label in months:
            ws.merge_cells(start_row=7, start_column=m_col, end_row=7, end_column=m_col + 3)
            ws.cell(row=7, column=m_col, value=m_label)
            for w_idx in range(4):
                ws.cell(row=8, column=m_col + w_idx, value=f"W{w_idx + 1}")
            m_col += 4

        ws.merge_cells(
            start_row=7, start_column=remarks_col, end_row=8, end_column=remarks_col
        )
        ws.cell(row=7, column=remarks_col, value="REMARKS")

        UnoMindaExcelStyles.style_range(
            ws,
            1,
            7,
            remarks_col,
            8,
            font=UnoMindaExcelStyles.HEADER_FONT,
            fill=UnoMindaExcelStyles.STEEL_HEADER_FILL,
            border=UnoMindaExcelStyles.HEADER_BORDER,
            alignment=UnoMindaExcelStyles.CENTER,
        )
        ws.row_dimensions[7].height = 20
        ws.row_dimensions[8].height = 18

        # -------------------------------------------------------------------
        # Gate Sections, Milestone Tracks & Dual-Row Activities
        # -------------------------------------------------------------------
        curr_row = 9

        for gate in sorted(project.gates, key=lambda g: g.gate_number):
            # Gate Section Banner
            ws.merge_cells(
                start_row=curr_row, start_column=1, end_row=curr_row, end_column=remarks_col
            )
            ws.cell(
                row=curr_row,
                column=1,
                value=f"Gate {gate.gate_number} — {gate.gate_name} [{gate.status}]",
            )
            UnoMindaExcelStyles.style_range(
                ws,
                1,
                curr_row,
                remarks_col,
                curr_row,
                font=UnoMindaExcelStyles.GATE_BANNER_FONT,
                fill=UnoMindaExcelStyles.GATE_BANNER_FILL,
                border=UnoMindaExcelStyles.GRID_BORDER,
                alignment=UnoMindaExcelStyles.LEFT,
            )
            ws.row_dimensions[curr_row].height = 20
            curr_row += 1

            # Render CUSTOMER SCHEDULE OTS & MINDA SCHEDULE directly under Gate 1
            if gate.gate_number == 1:
                milestone_tracks = [
                    ("CUSTOMER_OTS", "CUSTOMER SCHEDULE OTS"),
                    ("MINDA_INTERNAL", "MINDA SCHEDULE"),
                ]
                for track_key, track_title in milestone_tracks:
                    p_row = curr_row
                    a_row = curr_row + 1

                    ws.merge_cells(start_row=p_row, start_column=1, end_row=a_row, end_column=1)
                    ws.merge_cells(start_row=p_row, start_column=2, end_row=a_row, end_column=2)
                    ws.merge_cells(start_row=p_row, start_column=6, end_row=a_row, end_column=6)
                    ws.merge_cells(
                        start_row=p_row,
                        start_column=remarks_col,
                        end_row=a_row,
                        end_column=remarks_col,
                    )

                    ws.cell(row=p_row, column=2, value=track_title)
                    ws.cell(row=p_row, column=3, value="PLAN")
                    ws.cell(row=a_row, column=3, value="ACTUAL")

                    UnoMindaExcelStyles.style_range(
                        ws,
                        1,
                        p_row,
                        remarks_col,
                        p_row,
                        font=UnoMindaExcelStyles.SMALL_BOLD_FONT,
                        fill=UnoMindaExcelStyles.MILESTONE_ROW_FILL,
                        border=UnoMindaExcelStyles.PLAN_TOP_BORDER,
                        alignment=UnoMindaExcelStyles.CENTER,
                    )
                    UnoMindaExcelStyles.style_range(
                        ws,
                        1,
                        a_row,
                        remarks_col,
                        a_row,
                        font=UnoMindaExcelStyles.SMALL_BOLD_FONT,
                        fill=UnoMindaExcelStyles.MILESTONE_ROW_FILL,
                        border=UnoMindaExcelStyles.ACTUAL_BOTTOM_BORDER,
                        alignment=UnoMindaExcelStyles.CENTER,
                    )
                    ws.cell(row=p_row, column=2).alignment = UnoMindaExcelStyles.LEFT

                    track_items = [
                        m for m in project.milestones if m.track == track_key
                    ]
                    for ms in track_items:
                        if ms.plan_date:
                            p_bucket = DMPService.date_to_week_bucket(ms.plan_date)
                            if p_bucket and p_bucket.key in week_col_map:
                                col_i = week_col_map[p_bucket.key]
                                cell = ws.cell(row=p_row, column=col_i)
                                existing = f"{cell.value}\n" if cell.value else ""
                                cell.value = f"{existing}☆ {ms.milestone_label}"
                                cell.fill = UnoMindaExcelStyles.MILESTONE_STAR_FILL

                        if ms.actual_date:
                            a_bucket = DMPService.date_to_week_bucket(ms.actual_date)
                            if a_bucket and a_bucket.key in week_col_map:
                                col_i = week_col_map[a_bucket.key]
                                cell = ws.cell(row=a_row, column=col_i)
                                existing = f"{cell.value}\n" if cell.value else ""
                                cell.value = f"{existing}★ {ms.milestone_label}"
                                cell.fill = UnoMindaExcelStyles.GANTT_ACTUAL_OK_FILL

                    ws.row_dimensions[p_row].height = 22
                    ws.row_dimensions[a_row].height = 22
                    curr_row += 2

            # Render Gate DMP Activities (2 rows per activity: PLAN + ACTUAL)
            for act in sorted(gate.activities, key=lambda a: a.serial_no):
                p_row = curr_row
                a_row = curr_row + 1

                ws.merge_cells(start_row=p_row, start_column=1, end_row=a_row, end_column=1)
                ws.merge_cells(start_row=p_row, start_column=2, end_row=a_row, end_column=2)
                ws.merge_cells(start_row=p_row, start_column=6, end_row=a_row, end_column=6)
                ws.merge_cells(
                    start_row=p_row,
                    start_column=remarks_col,
                    end_row=a_row,
                    end_column=remarks_col,
                )

                ws.cell(row=p_row, column=1, value=act.serial_no)
                ws.cell(row=p_row, column=2, value=act.activity_name)
                ws.cell(row=p_row, column=3, value="PLAN")
                ws.cell(row=a_row, column=3, value="ACTUAL")
                ws.cell(row=p_row, column=6, value=act.apqp_sno or "")
                ws.cell(row=p_row, column=remarks_col, value=act.remarks or "")

                is_na = (not act.is_applicable) or act.status == "NA"
                if is_na:
                    ws.cell(row=p_row, column=4, value="N/A")
                    ws.cell(row=p_row, column=5, value="N/A")
                    ws.cell(row=a_row, column=4, value="N/A")
                    ws.cell(row=a_row, column=5, value="N/A")
                else:
                    ws.cell(row=p_row, column=4, value=cls._fmt_date(act.plan_start_date))
                    ws.cell(row=p_row, column=5, value=cls._fmt_date(act.plan_end_date))
                    ws.cell(row=a_row, column=4, value=cls._fmt_date(act.actual_start_date))
                    ws.cell(row=a_row, column=5, value=cls._fmt_date(act.actual_end_date))

                UnoMindaExcelStyles.style_range(
                    ws,
                    1,
                    p_row,
                    remarks_col,
                    p_row,
                    font=UnoMindaExcelStyles.BODY_FONT,
                    fill=UnoMindaExcelStyles.PLAN_ROW_FILL,
                    border=UnoMindaExcelStyles.PLAN_TOP_BORDER,
                    alignment=UnoMindaExcelStyles.CENTER,
                )
                UnoMindaExcelStyles.style_range(
                    ws,
                    1,
                    a_row,
                    remarks_col,
                    a_row,
                    font=UnoMindaExcelStyles.BODY_FONT,
                    fill=UnoMindaExcelStyles.ACTUAL_ROW_FILL,
                    border=UnoMindaExcelStyles.ACTUAL_BOTTOM_BORDER,
                    alignment=UnoMindaExcelStyles.CENTER,
                )
                ws.cell(row=p_row, column=2).alignment = UnoMindaExcelStyles.LEFT
                ws.cell(row=p_row, column=remarks_col).alignment = UnoMindaExcelStyles.LEFT
                ws.cell(row=p_row, column=3).font = UnoMindaExcelStyles.SMALL_BOLD_FONT
                ws.cell(row=a_row, column=3).font = UnoMindaExcelStyles.SMALL_BOLD_FONT

                # Plot PLAN & ACTUAL W1-W4 Gantt Bars
                if not is_na:
                    plan_buckets = DMPService.expand_week_buckets(
                        act.plan_start_date, act.plan_end_date
                    )
                    plan_cols = [
                        week_col_map[b.key]
                        for b in plan_buckets
                        if b.key in week_col_map
                    ]
                    for idx_c, col_i in enumerate(plan_cols):
                        cell = ws.cell(row=p_row, column=col_i)
                        cell.fill = UnoMindaExcelStyles.GANTT_PLAN_FILL
                        if len(plan_cols) == 1:
                            cell.value = "▽○"
                        elif idx_c == 0:
                            cell.value = "▽─"
                        elif idx_c == len(plan_cols) - 1:
                            cell.value = "─○"
                        else:
                            cell.value = "──"

                    actual_buckets = DMPService.expand_week_buckets(
                        act.actual_start_date, act.actual_end_date
                    )
                    actual_cols = [
                        week_col_map[b.key]
                        for b in actual_buckets
                        if b.key in week_col_map
                    ]
                    _, is_delayed = DMPService.compute_activity_metrics(act)
                    actual_fill = (
                        UnoMindaExcelStyles.GANTT_ACTUAL_DELAY_FILL
                        if (is_delayed or act.status in ("DELAYED", "CLOSED_WITH_DELAY"))
                        else UnoMindaExcelStyles.GANTT_ACTUAL_OK_FILL
                    )
                    for idx_c, col_i in enumerate(actual_cols):
                        cell = ws.cell(row=a_row, column=col_i)
                        cell.fill = actual_fill
                        if len(actual_cols) == 1:
                            cell.value = "▼●"
                        elif idx_c == 0:
                            cell.value = "▼━"
                        elif idx_c == len(actual_cols) - 1:
                            cell.value = "━●"
                        else:
                            cell.value = "━━"

                ws.row_dimensions[p_row].height = 17
                ws.row_dimensions[a_row].height = 17
                curr_row += 2

        # -------------------------------------------------------------------
        # Column Widths, Freeze Panes & Landscape Print Setup
        # -------------------------------------------------------------------
        ws.column_dimensions["A"].width = 6
        ws.column_dimensions["B"].width = 42
        ws.column_dimensions["C"].width = 9
        ws.column_dimensions["D"].width = 12
        ws.column_dimensions["E"].width = 12
        ws.column_dimensions["F"].width = 9
        for col_i in range(first_week_col, last_week_col + 1):
            ws.column_dimensions[get_column_letter(col_i)].width = 5.5
        ws.column_dimensions[get_column_letter(remarks_col)].width = 28

        ws.freeze_panes = "G9"
        ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
        ws.page_setup.paperSize = ws.PAPERSIZE_A3
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0

        stream = io.BytesIO()
        wb.save(stream)
        stream.seek(0)

        filename = f"DMP_{project.project_code}_{project.customer_name}_{project.model_name}.xlsx"
        return stream, filename
import io
import re
import uuid
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException, status
from openpyxl import load_workbook
from openpyxl.worksheet.worksheet import Worksheet
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.apqp_templates import populate_project_defaults
from app.models.apqp import (
    DMPActivity,
    DMPRevision,
    Project,
    ProjectGate,
    ProjectMilestone,
)
from app.models.identity import Team, User
from app.schemas.import_export import (
    DMPExcelImportResponse,
    ImportedActivityPreview,
    ImportedMilestonePreview,
)
from app.services.checklist_service import ChecklistService
from app.services.dmp_service import DMPService, MONTH_ABBR

MONTH_NAME_TO_NUM = {name.lower(): idx for idx, name in enumerate(MONTH_ABBR) if name}

MILESTONE_KEYWORD_MAP: List[Tuple[str, str, str, List[str]]] = [
    ("CUSTOMER_OTS", "PO_LOI", "PO / LOI Go Ahead", ["po", "loi"]),
    ("CUSTOMER_OTS", "TOOL_CUTTING", "Tool Cutting Go Ahead / Drg Release", ["tool cutting", "drg release"]),
    ("CUSTOMER_OTS", "T0_T1", "T0 & T1", ["t0", "t1"]),
    ("CUSTOMER_OTS", "ES2", "ES2", ["es2"]),
    ("CUSTOMER_OTS", "PAV", "PAV", ["pav"]),
    ("CUSTOMER_OTS", "PPAP", "PPAP", ["ppap"]),
    ("CUSTOMER_OTS", "SOP", "SOP", ["sop"]),
    ("MINDA_INTERNAL", "UPPT", "UPPT", ["uppt"]),
    ("MINDA_INTERNAL", "HVPT", "HVPT", ["hvpt"]),
]


class ExcelImportService:
    """Parses legacy Uno Minda Design Micro Plan (.xlsx) sheets into APQP records."""

    @staticmethod
    def _clean_str(val: Any) -> str:
        if val is None:
            return ""
        return re.sub(r"\s+", " ", str(val)).strip()

    @classmethod
    def _split_list_cell(cls, val: Any) -> List[str]:
        if val is None:
            return []
        raw = str(val).strip()
        if not raw or raw.upper() in ("N/A", "NA", "-"):
            return []
        parts = re.split(r"[\n,;]+", raw)
        cleaned = []
        for p in parts:
            item = re.sub(r"^\d+[\.\)]\s*", "", p).strip()
            if item and item.upper() not in ("N/A", "NA"):
                cleaned.append(item)
        return cleaned

    @classmethod
    def _parse_excel_date(cls, val: Any) -> Tuple[Optional[date], bool]:
        """
        Parses Excel date values (datetime/date objects or strings like '21.03.2026', '21-03-2026', '2026-03-21').
        Returns (parsed_date, is_na_flag).
        """
        if val is None:
            return None, False

        if isinstance(val, datetime):
            return val.date(), False
        if isinstance(val, date):
            return val, False

        text = cls._clean_str(val)
        if not text:
            return None, False
        if text.upper() in ("N/A", "NA", "NOT APPLICABLE"):
            return None, True

        for fmt in ("%d.%m.%Y", "%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d", "%d.%m.%y", "%d-%b-%Y", "%d-%b-%y"):
            try:
                return datetime.strptime(text, fmt).date(), False
            except ValueError:
                continue

        return None, False

    @staticmethod
    def _normalize_activity_key(name: str) -> str:
        return re.sub(r"[^a-z0-9]+", "", name.lower())

    @classmethod
    def _extract_header_metadata(cls, ws: Worksheet) -> Dict[str, Any]:
        """Scans rows 1..8 for Uno Minda DMP header blocks (Part Nos, Product Names, Revision)."""
        part_numbers: List[str] = []
        cust_products: List[str] = []
        minda_products: List[str] = []
        rev_no = "01"
        rev_note = "Imported from Legacy DMP"
        rev_date: Optional[date] = None

        for r in range(1, min(9, ws.max_row + 1)):
            for c in range(1, min(ws.max_column + 1, 60)):
                label = cls._clean_str(ws.cell(row=r, column=c).value).upper()
                if not label:
                    continue

                if "CUSTOMER PRODUCT NO" in label or "CUST. PART NO" in label:
                    below_val = ws.cell(row=r + 1, column=c).value
                    part_numbers = cls._split_list_cell(below_val)
                elif "CUST. PRODUCT NAME" in label or "CUSTOMER PRODUCT NAME" in label:
                    below_val = ws.cell(row=r + 1, column=c).value
                    cust_products = cls._split_list_cell(below_val)
                elif "MINDA PRODUCT NAME" in label:
                    below_val = ws.cell(row=r + 1, column=c).value
                    minda_products = cls._split_list_cell(below_val)
                elif label == "REVISION":
                    # Revision mini-table stores latest revision in rows above the 'REVISION' header
                    for rev_r in range(1, r):
                        cand_note = cls._clean_str(ws.cell(row=rev_r, column=c).value)
                        if cand_note and cand_note.upper() != "REVISION":
                            cand_sn = cls._clean_str(ws.cell(row=rev_r, column=c - 1).value)
                            cand_dt, _ = cls._parse_excel_date(ws.cell(row=rev_r, column=c + 1).value)
                            if cand_sn:
                                rev_no = cand_sn.zfill(2) if cand_sn.isdigit() else cand_sn
                            rev_note = cand_note
                            if cand_dt:
                                rev_date = cand_dt
                            break

        return {
            "part_numbers": part_numbers,
            "cust_products": cust_products,
            "minda_products": minda_products,
            "rev_no": rev_no,
            "rev_note": rev_note,
            "rev_date": rev_date,
        }

    @classmethod
    def _build_col_to_date_map(cls, ws: Worksheet, header_row: int) -> Dict[int, date]:
        """Maps week columns (W1..W4 under Mon-YY headers) to approximate calendar dates."""
        col_dates: Dict[int, date] = {}
        active_year: Optional[int] = None
        active_month: Optional[int] = None

        for c in range(1, ws.max_column + 1):
            month_raw = cls._clean_str(ws.cell(row=header_row, column=c).value)
            week_raw = cls._clean_str(ws.cell(row=header_row + 1, column=c).value).upper()

            m_match = re.match(r"^([A-Za-z]{3})[-/](\d{2,4})$", month_raw)
            if m_match:
                m_abbr = m_match.group(1).lower()
                y_str = m_match.group(2)
                if m_abbr in MONTH_NAME_TO_NUM:
                    active_month = MONTH_NAME_TO_NUM[m_abbr]
                    active_year = int(y_str) + 2000 if len(y_str) == 2 else int(y_str)

            w_match = re.match(r"^W([1-4])$", week_raw)
            if w_match and active_year and active_month:
                w_num = int(w_match.group(1))
                approx_day = min(28, (w_num - 1) * 7 + 4)
                col_dates[c] = date(active_year, active_month, approx_day)

        return col_dates

    @classmethod
    def _find_table_structure(cls, ws: Worksheet) -> Dict[str, int]:
        """Locates the main DMP table header row and key column indices."""
        for r in range(1, min(15, ws.max_row + 1)):
            row_map: Dict[str, int] = {}
            for c in range(1, min(15, ws.max_column + 1)):
                val = cls._clean_str(ws.cell(row=r, column=c).value).upper()
                if val in ("S.NO", "S.N", "S.N."):
                    row_map["sno_col"] = c
                elif "ACTIVIT" in val:
                    row_map["act_col"] = c
                elif val in ("TRACK", "PLAN / ACTUAL", "PLAN/ACTUAL"):
                    row_map["track_col"] = c
                elif "START" in val:
                    row_map["start_col"] = c
                elif "END" in val:
                    row_map["end_col"] = c
                elif "APQP" in val:
                    row_map["apqp_col"] = c

            if "act_col" in row_map and "start_col" in row_map and "end_col" in row_map:
                row_map["header_row"] = r
                row_map.setdefault("sno_col", 1)
                row_map.setdefault("track_col", row_map["act_col"] + 1)
                row_map.setdefault("apqp_col", row_map["end_col"] + 1)
                return row_map

        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid DMP Excel format: Could not locate 'ACTIVITIES', 'START DATE', and 'END DATE' columns.",
        )

    @classmethod
    async def import_legacy_dmp_xlsx(
        cls,
        db: AsyncSession,
        file_bytes: bytes,
        customer_name: str,
        model_name: str,
        responsible_dsn_id: uuid.UUID,
        created_by_id: uuid.UUID,
        plant_location: str = "BWL",
        development_type: str = "BTP",
        category: str = "A1",
        project_code: Optional[str] = None,
        umkl_code: Optional[str] = None,
        team_id: Optional[uuid.UUID] = None,
        dry_run: bool = False,
    ) -> DMPExcelImportResponse:
        """
        Parses an uploaded Uno Minda DMP .xlsx file.
        When dry_run=True, returns a full validation preview without writing to PostgreSQL.
        When dry_run=False, creates the Project, populates default gates/checksheets,
        and applies all parsed DMP dates, N/A flags, milestones, and revision info.
        """
        try:
            wb = load_workbook(filename=io.BytesIO(file_bytes), data_only=True)
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unable to read .xlsx file: {exc}",
            )

        # Select worksheet matching DMP or fallback to active sheet
        ws = wb.active
        for sheet_name in wb.sheetnames:
            if "DMP" in sheet_name.upper() or "MICRO" in sheet_name.upper():
                ws = wb[sheet_name]
                break

        warnings: List[str] = []
        meta = cls._extract_header_metadata(ws)
        cols = cls._find_table_structure(ws)
        header_row = cols["header_row"]
        col_to_date = cls._build_col_to_date_map(ws, header_row)

        # Find Remarks column if present
        remarks_col: Optional[int] = None
        for c in range(cols["apqp_col"] + 1, ws.max_column + 1):
            if "REMARK" in cls._clean_str(ws.cell(row=header_row, column=c).value).upper():
                remarks_col = c
                break

        # Validate Responsible DSN & optional Team
        dsn_user = (
            await db.execute(select(User).where(User.id == responsible_dsn_id))
        ).scalar_one_or_none()
        if not dsn_user or dsn_user.is_deleted or not dsn_user.is_active:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Responsible Design Engineer not found or inactive.",
            )

        if team_id:
            team = (
                await db.execute(select(Team).where(Team.id == team_id))
            ).scalar_one_or_none()
            if not team or not team.is_active:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Assigned CFT team not found.",
                )

        # Walk rows below table header
        current_gate_num = 1
        parsed_milestones: Dict[Tuple[str, str], Dict[str, Any]] = {}
        parsed_activities: List[Dict[str, Any]] = []

        r = header_row + 2
        while r <= ws.max_row:
            col_a = cls._clean_str(ws.cell(row=r, column=cols["sno_col"]).value)
            act_name = cls._clean_str(ws.cell(row=r, column=cols["act_col"]).value)
            track_val = cls._clean_str(ws.cell(row=r, column=cols["track_col"]).value).upper()

            # Detect Gate section banner (e.g., "Gate 1", "Gate 2 — Design Review")
            gate_match = re.search(r"\bGATE\s*[-:]?\s*([1-4])\b", f"{col_a} {act_name}", re.IGNORECASE)
            if gate_match and not track_val:
                current_gate_num = int(gate_match.group(1))
                r += 1
                continue

            # Detect Milestone Track rows (CUSTOMER SCHEDULE OTS / MINDA SCHEDULE)
            upper_act = act_name.upper()
            if "CUSTOMER SCHEDULE" in upper_act or "MINDA SCHEDULE" in upper_act:
                p_row = r
                a_row = r + 1 if r + 1 <= ws.max_row else r
                for c_idx, approx_dt in col_to_date.items():
                    p_cell_txt = cls._clean_str(ws.cell(row=p_row, column=c_idx).value).lower()
                    a_cell_txt = cls._clean_str(ws.cell(row=a_row, column=c_idx).value).lower()

                    for track_code, ms_code, ms_label, keywords in MILESTONE_KEYWORD_MAP:
                        if any(kw in p_cell_txt for kw in keywords):
                            entry = parsed_milestones.setdefault(
                                (track_code, ms_code),
                                {
                                    "track": track_code,
                                    "milestone_code": ms_code,
                                    "milestone_label": ms_label,
                                    "plan_date": None,
                                    "actual_date": None,
                                },
                            )
                            entry["plan_date"] = approx_dt

                        if any(kw in a_cell_txt for kw in keywords):
                            entry = parsed_milestones.setdefault(
                                (track_code, ms_code),
                                {
                                    "track": track_code,
                                    "milestone_code": ms_code,
                                    "milestone_label": ms_label,
                                    "plan_date": None,
                                    "actual_date": None,
                                },
                            )
                            entry["actual_date"] = approx_dt

                r += 2 if a_row > p_row else 1
                continue

            # Detect Dual-Row Activity (PLAN row followed by ACTUAL row)
            if act_name and track_val in ("PLAN", ""):
                next_track = (
                    cls._clean_str(ws.cell(row=r + 1, column=cols["track_col"]).value).upper()
                    if r + 1 <= ws.max_row
                    else ""
                )
                has_actual_row = next_track == "ACTUAL"

                p_start, p_start_na = cls._parse_excel_date(
                    ws.cell(row=r, column=cols["start_col"]).value
                )
                p_end, p_end_na = cls._parse_excel_date(
                    ws.cell(row=r, column=cols["end_col"]).value
                )

                a_start, a_start_na = (None, False)
                a_end, a_end_na = (None, False)
                if has_actual_row:
                    a_start, a_start_na = cls._parse_excel_date(
                        ws.cell(row=r + 1, column=cols["start_col"]).value
                    )
                    a_end, a_end_na = cls._parse_excel_date(
                        ws.cell(row=r + 1, column=cols["end_col"]).value
                    )

                is_na = p_start_na or p_end_na or a_start_na or a_end_na
                apqp_sno_raw = cls._clean_str(ws.cell(row=r, column=cols["apqp_col"]).value)
                remarks_raw = (
                    cls._clean_str(ws.cell(row=r, column=remarks_col).value)
                    if remarks_col
                    else ""
                )

                sno_int = int(col_a) if col_a.isdigit() else len(parsed_activities) + 1
                parsed_activities.append(
                    {
                        "gate_number": current_gate_num,
                        "serial_no": sno_int,
                        "apqp_sno": apqp_sno_raw or None,
                        "activity_name": act_name,
                        "is_applicable": not is_na,
                        "plan_start_date": None if is_na else p_start,
                        "plan_end_date": None if is_na else p_end,
                        "actual_start_date": None if is_na else a_start,
                        "actual_end_date": None if is_na else a_end,
                        "remarks": remarks_raw or None,
                    }
                )
                r += 2 if has_actual_row else 1
                continue

            r += 1

        if not parsed_activities:
            warnings.append("No dual-row PLAN/ACTUAL activities were detected; default APQP template activities will be used.")

        # Build Project or Dry-Run Preview
        normalized_plant = plant_location.strip().upper()
        normalized_customer = customer_name.strip().upper()
        normalized_model = model_name.strip().upper()

        if project_code and project_code.strip():
            final_project_code = project_code.strip().upper()
            dup = (
                await db.execute(
                    select(Project.id).where(Project.project_code == final_project_code)
                )
            ).scalar_one_or_none()
            if dup:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Project code '{final_project_code}' already exists.",
                )
        else:
            year = datetime.now(timezone.utc).year
            prefix = f"PRJ-{year}-"
            cnt = (
                await db.execute(
                    select(func.count(Project.id)).where(Project.project_code.like(f"{prefix}%"))
                )
            ).scalar_one() + 1
            final_project_code = f"{prefix}{cnt:04d}"

        if dry_run:
            act_previews = []
            for idx, item in enumerate(parsed_activities, start=1):
                temp_act = DMPActivity(
                    is_applicable=item["is_applicable"],
                    plan_start_date=item["plan_start_date"],
                    plan_end_date=item["plan_end_date"],
                    actual_start_date=item["actual_start_date"],
                    actual_end_date=item["actual_end_date"],
                )
                derived_status = DMPService.derive_activity_status(temp_act)
                act_previews.append(
                    ImportedActivityPreview(
                        gate_number=item["gate_number"],
                        serial_no=idx,
                        apqp_sno=item["apqp_sno"],
                        activity_name=item["activity_name"],
                        is_applicable=item["is_applicable"],
                        plan_start_date=item["plan_start_date"],
                        plan_end_date=item["plan_end_date"],
                        actual_start_date=item["actual_start_date"],
                        actual_end_date=item["actual_end_date"],
                        status=derived_status,
                        remarks=item["remarks"],
                        matched_template=bool(item["apqp_sno"]),
                    )
                )

            ms_previews = [
                ImportedMilestonePreview(
                    track=m["track"],
                    milestone_code=m["milestone_code"],
                    milestone_label=m["milestone_label"],
                    plan_date=m["plan_date"],
                    actual_date=m["actual_date"],
                    status="COMPLETED" if m["actual_date"] else "PENDING",
                )
                for m in parsed_milestones.values()
            ]

            return DMPExcelImportResponse(
                dry_run=True,
                message="Dry-run parse completed successfully. Set dry_run=false to commit project to database.",
                project_code=final_project_code,
                customer_name=normalized_customer,
                model_name=normalized_model,
                development_type=development_type,
                plant_location=normalized_plant,
                category=category,
                extracted_part_numbers=meta["part_numbers"],
                extracted_customer_products=meta["cust_products"],
                extracted_minda_products=meta["minda_products"],
                extracted_revision_number=meta["rev_no"],
                extracted_revision_note=meta["rev_note"],
                extracted_revision_date=meta["rev_date"],
                milestones_matched=len(ms_previews),
                activities_parsed=len(act_previews),
                activities_matched_to_template=sum(1 for a in act_previews if a.matched_template),
                custom_activities_added=sum(1 for a in act_previews if not a.matched_template),
                warnings=warnings,
                milestones_preview=ms_previews,
                activities_preview=act_previews,
            )

        # Persist Project & Bootstrap Defaults
        project = Project(
            project_code=final_project_code,
            development_type=development_type,
            customer_name=normalized_customer,
            model_name=normalized_model,
            customer_part_numbers=meta["part_numbers"],
            customer_product_names=meta["cust_products"],
            minda_product_names=meta["minda_products"],
            umkl_code=umkl_code.strip() if umkl_code else None,
            plant_location=normalized_plant,
            category=category,
            mds_release_status="RELEASED" if meta["rev_date"] else "NOT_RELEASED",
            mds_release_date=meta["rev_date"],
            microplan_release_date=meta["rev_date"],
            responsible_dsn_id=dsn_user.id,
            team_id=team_id,
            created_by_id=created_by_id,
        )
        db.add(project)
        await db.flush()

        gates = await populate_project_defaults(
            db=db,
            project=project,
            created_by_id=created_by_id,
            revision_date=meta["rev_date"],
        )
        gates_by_num = {g.gate_number: g for g in gates}

        # Update initial revision metadata if extracted from Excel
        init_rev = (
            await db.execute(
                select(DMPRevision).where(DMPRevision.project_id == project.id)
            )
        ).scalar_one_or_none()
        if init_rev:
            init_rev.revision_number = meta["rev_no"]
            init_rev.revision_note = meta["rev_note"]
            if meta["rev_date"]:
                init_rev.revision_date = meta["rev_date"]

        # Apply parsed milestones
        existing_ms = {
            (m.track, m.milestone_code): m
            for m in (
                await db.execute(
                    select(ProjectMilestone).where(ProjectMilestone.project_id == project.id)
                )
            )
            .scalars()
            .all()
        }
        for key, m_data in parsed_milestones.items():
            ms_obj = existing_ms.get(key)
            if ms_obj:
                if m_data["plan_date"]:
                    ms_obj.plan_date = m_data["plan_date"]
                if m_data["actual_date"]:
                    ms_obj.actual_date = m_data["actual_date"]
                    ms_obj.status = "COMPLETED"

        # Match and apply parsed DMP activities
        existing_acts = (
            await db.execute(
                select(DMPActivity)
                .options(selectinload(DMPActivity.gate))
                .where(DMPActivity.project_id == project.id)
            )
        ).scalars().all()

        by_gate_apqp: Dict[Tuple[int, str], DMPActivity] = {}
        by_gate_name: Dict[Tuple[int, str], DMPActivity] = {}
        max_sno_by_gate: Dict[int, int] = {1: 0, 2: 0, 3: 0, 4: 0}

        for act in existing_acts:
            g_num = act.gate.gate_number
            max_sno_by_gate[g_num] = max(max_sno_by_gate[g_num], act.serial_no)
            if act.apqp_sno:
                by_gate_apqp[(g_num, act.apqp_sno.strip())] = act
            by_gate_name[(g_num, cls._normalize_activity_key(act.activity_name))] = act

        matched_count = 0
        custom_count = 0
        act_previews_out: List[ImportedActivityPreview] = []

        for item in parsed_activities:
            g_num = item["gate_number"]
            target_gate = gates_by_num[g_num]
            norm_name = cls._normalize_activity_key(item["activity_name"])

            matched_act: Optional[DMPActivity] = None
            if item["apqp_sno"] and (g_num, item["apqp_sno"]) in by_gate_apqp:
                matched_act = by_gate_apqp[(g_num, item["apqp_sno"])]
            elif (g_num, norm_name) in by_gate_name:
                matched_act = by_gate_name[(g_num, norm_name)]

            if matched_act:
                matched_count += 1
                matched_act.is_applicable = item["is_applicable"]
                matched_act.plan_start_date = item["plan_start_date"]
                matched_act.plan_end_date = item["plan_end_date"]
                matched_act.actual_start_date = item["actual_start_date"]
                matched_act.actual_end_date = item["actual_end_date"]
                if item["remarks"]:
                    matched_act.remarks = item["remarks"]
                matched_act.status = DMPService.derive_activity_status(matched_act)
                target_act = matched_act
            else:
                custom_count += 1
                max_sno_by_gate[g_num] += 1
                custom_act = DMPActivity(
                    project_id=project.id,
                    gate_id=target_gate.id,
                    serial_no=max_sno_by_gate[g_num],
                    apqp_sno=item["apqp_sno"],
                    activity_name=item["activity_name"],
                    is_applicable=item["is_applicable"],
                    is_mandatory=True,
                    owner_user_id=dsn_user.id,
                    plan_start_date=item["plan_start_date"],
                    plan_end_date=item["plan_end_date"],
                    actual_start_date=item["actual_start_date"],
                    actual_end_date=item["actual_end_date"],
                    remarks=item["remarks"],
                )
                custom_act.status = DMPService.derive_activity_status(custom_act)
                db.add(custom_act)
                target_act = custom_act

            act_previews_out.append(
                ImportedActivityPreview(
                    gate_number=g_num,
                    serial_no=target_act.serial_no,
                    apqp_sno=target_act.apqp_sno,
                    activity_name=target_act.activity_name,
                    is_applicable=target_act.is_applicable,
                    plan_start_date=target_act.plan_start_date,
                    plan_end_date=target_act.plan_end_date,
                    actual_start_date=target_act.actual_start_date,
                    actual_end_date=target_act.actual_end_date,
                    status=target_act.status,
                    remarks=target_act.remarks,
                    matched_template=matched_act is not None,
                )
            )

        await db.flush()
        await ChecklistService.recalculate_project_health(db, project.id)
        await db.commit()

        return DMPExcelImportResponse(
            dry_run=False,
            message=f"Legacy DMP imported successfully into project '{project.project_code}'.",
            project_id=project.id,
            project_code=project.project_code,
            customer_name=project.customer_name,
            model_name=project.model_name,
            development_type=project.development_type,
            plant_location=project.plant_location,
            category=project.category,
            extracted_part_numbers=meta["part_numbers"],
            extracted_customer_products=meta["cust_products"],
            extracted_minda_products=meta["minda_products"],
            extracted_revision_number=meta["rev_no"],
            extracted_revision_note=meta["rev_note"],
            extracted_revision_date=meta["rev_date"],
            milestones_matched=len(parsed_milestones),
            activities_parsed=len(parsed_activities),
            activities_matched_to_template=matched_count,
            custom_activities_added=custom_count,
            warnings=warnings,
            milestones_preview=[
                ImportedMilestonePreview(
                    track=m["track"],
                    milestone_code=m["milestone_code"],
                    milestone_label=m["milestone_label"],
                    plan_date=m["plan_date"],
                    actual_date=m["actual_date"],
                    status="COMPLETED" if m["actual_date"] else "PENDING",
                )
                for m in parsed_milestones.values()
            ],
            activities_preview=act_previews_out,
        )
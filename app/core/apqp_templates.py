import uuid
from datetime import date, datetime, timezone
from typing import Any, Dict, List

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.apqp import (
    ChecklistResponse,
    ChecklistTemplate,
    ChecklistTemplateItem,
    DMPActivity,
    DMPRevision,
    Project,
    ProjectChecklist,
    ProjectGate,
    ProjectMilestone,
)
from app.models.cad_storage import CadPart, CadProduct
from app.services.cloudinary_service import CloudinaryService

# ---------------------------------------------------------------------------
# 1. Official 4-Gate Workflow Definition
# ---------------------------------------------------------------------------
APQP_GATES_DEFINITION: List[Dict[str, Any]] = [
    {
        "gate_number": 1,
        "gate_code": "G1_REQUIREMENT_REVIEW",
        "gate_name": "Requirement Review",
    },
    {
        "gate_number": 2,
        "gate_code": "G2_DESIGN_REVIEW",
        "gate_name": "Design Review",
    },
    {
        "gate_number": 3,
        "gate_code": "G3_VALIDATION_REVIEW",
        "gate_name": "Validation Review",
    },
    {
        "gate_number": 4,
        "gate_code": "G4_RELEASE_APPROVAL",
        "gate_name": "Release Approval",
    },
]

# ---------------------------------------------------------------------------
# 2. Customer OTS & Minda Internal Milestone Tracks
# ---------------------------------------------------------------------------
DEFAULT_MILESTONES: List[Dict[str, str]] = [
    {"track": "CUSTOMER_OTS", "milestone_code": "PO_LOI", "milestone_label": "PO / LOI Go Ahead"},
    {"track": "CUSTOMER_OTS", "milestone_code": "TOOL_CUTTING", "milestone_label": "Tool Cutting Go Ahead / Drg Release"},
    {"track": "CUSTOMER_OTS", "milestone_code": "T0_T1", "milestone_label": "T0 & T1"},
    {"track": "CUSTOMER_OTS", "milestone_code": "ES2", "milestone_label": "ES2"},
    {"track": "CUSTOMER_OTS", "milestone_code": "PAV", "milestone_label": "PAV"},
    {"track": "CUSTOMER_OTS", "milestone_code": "PPAP", "milestone_label": "PPAP"},
    {"track": "CUSTOMER_OTS", "milestone_code": "SOP", "milestone_label": "SOP"},
    {"track": "MINDA_INTERNAL", "milestone_code": "UPPT", "milestone_label": "UPPT"},
    {"track": "MINDA_INTERNAL", "milestone_code": "HVPT", "milestone_label": "HVPT"},
]

# ---------------------------------------------------------------------------
# 3. Default Design Micro Plan (DMP) Activities by Gate
# ---------------------------------------------------------------------------
DEFAULT_DMP_ACTIVITIES: Dict[int, List[Dict[str, Any]]] = {
    1: [
        {"serial_no": 1, "apqp_sno": "2", "activity_name": "Customer input & legal requirement capturing", "is_mandatory": True},
        {"serial_no": 2, "apqp_sno": "3", "activity_name": "Concept finalization", "is_mandatory": True},
        {"serial_no": 3, "apqp_sno": "4", "activity_name": "Costing BOM with exploded view release", "is_mandatory": True},
        {"serial_no": 4, "apqp_sno": "5", "activity_name": "Initial control classification finalization", "is_mandatory": True},
        {"serial_no": 5, "apqp_sno": "6", "activity_name": "Benchmarking (Internal reference, competitor, collaborator)", "is_mandatory": False},
        {"serial_no": 6, "apqp_sno": None, "activity_name": "Reference drawing release", "is_mandatory": True},
    ],
    2: [
        {"serial_no": 1, "apqp_sno": "13", "activity_name": "Submission of Design Micro Plan to NPC", "is_mandatory": True},
        {"serial_no": 2, "apqp_sno": "14", "activity_name": "BOM / Part details release", "is_mandatory": True},
        {"serial_no": 3, "apqp_sno": "15", "activity_name": "DESIGN REVIEW 1", "is_mandatory": True},
        {"serial_no": 4, "apqp_sno": None, "activity_name": "QUALITY FUNCTION DEPLOYMENT", "is_mandatory": False},
        {"serial_no": 5, "apqp_sno": None, "activity_name": "CAD MODELING", "is_mandatory": True},
        {"serial_no": 6, "apqp_sno": "16", "activity_name": "Z PARTS & NEW RAW MATERIAL REVIEW", "is_mandatory": True},
        {"serial_no": 7, "apqp_sno": "17", "activity_name": "PROPOSAL DWG TO CUSTOMER (IF REQUIRED)", "is_mandatory": False},
        {"serial_no": 8, "apqp_sno": "18", "activity_name": "PROTOTYPE DEVELOPMENT & SUBMISSION TO CUSTOMER (IF REQD)", "is_mandatory": False},
        {"serial_no": 9, "apqp_sno": "19", "activity_name": "Confirmation of actions against past failure", "is_mandatory": True},
        {"serial_no": 10, "apqp_sno": "21", "activity_name": "DRBFM / DFMEA (Product)", "is_mandatory": True},
    ],
    3: [
        {"serial_no": 1, "apqp_sno": "22", "activity_name": "DVP&R (Proto / DV / PV) Plan & Execution", "is_mandatory": True},
        {"serial_no": 2, "apqp_sno": "23", "activity_name": "Proto Build Control Plan Release", "is_mandatory": True},
        {"serial_no": 3, "apqp_sno": "24", "activity_name": "Tooling & Supplier Drawing Release", "is_mandatory": True},
        {"serial_no": 4, "apqp_sno": "25", "activity_name": "Design & Manufacturing Review (Subsystem / Component)", "is_mandatory": True},
        {"serial_no": 5, "apqp_sno": "26", "activity_name": "UPPT Trial & Validation Review", "is_mandatory": True},
    ],
    4: [
        {"serial_no": 1, "apqp_sno": "27", "activity_name": "HVPT Trial & Process Capability (Cpk >= 1.33) Verification", "is_mandatory": True},
        {"serial_no": 2, "apqp_sno": "28", "activity_name": "Final PPAP Documentation & Customer Submission", "is_mandatory": True},
        {"serial_no": 3, "apqp_sno": "29", "activity_name": "Final Production Drawing & Engineering BOM Sign-off", "is_mandatory": True},
        {"serial_no": 4, "apqp_sno": "30", "activity_name": "SOP Readiness & Handover to Plant Production", "is_mandatory": True},
    ],
}

# ---------------------------------------------------------------------------
# 4. Standardized SOP Checksheet Templates (Master Matrix Checkpoints)
# ---------------------------------------------------------------------------
DEFAULT_CHECKLIST_TEMPLATES: List[Dict[str, Any]] = [
    {
        "sop_code": "SOP_0703_F56",
        "title": "Checksheet - Customer Input Requirements",
        "gate_number": 1,
        "checkpoint_key": "CUSTOMER_INPUT_REQ",
        "items": [
            ("1", "Are all customer SOR / RFQ technical specifications, 3D CAD math data, and 2D drawings received and logged?"),
            ("2", "Are regulatory, homologation, and statutory safety requirements (AIS / CMVR / IMDS) identified?"),
            ("3", "Are customer packaging, labeling, traceability, and delivery milestones clearly defined?"),
            ("4", "Have lessons learned and past warranty/field failures from similar platforms been reviewed?"),
        ],
    },
    {
        "sop_code": "SOP_0703_F57",
        "title": "Checksheet - Team Feasibility Commitment",
        "gate_number": 1,
        "checkpoint_key": "TEAM_FEASIBILITY",
        "items": [
            ("1", "Has Team Feasibility Commitment been agreed and signed by all the stakeholders with following Considerations?"),
            ("1.A", "Is product adequately defined to enable feasibility evaluation?"),
            ("1.B", "Can engineering Performance target be met as written?"),
            ("1.C", "Can product be manufactured to tolerances specified on the drawings?"),
            ("1.D", "Can product be manufactured with Cpk's that meet requirements or is 100% gaging used in process?"),
            ("1.E", "Is there adequate capacity to produce product?"),
            ("1.F", "Can product be manufactured w/o incurring any unusual costs for capital equipment / tooling etc.?"),
            ("1.G", "Is SPC required on products? Is it currently being used on similar products?"),
            ("1.H", "Are the processes in control and stable? Are Cpk's greater than 1.33?"),
            ("1.I", "Are there deviations? Is there an agreed plan to resolve these deviations?"),
            ("11", "Has team identified potential bottlenecks and constraints during the feasibility commitment process? How are they addressed?"),
            ("12", "Are there potential conflicts or disagreements among team members during the feasibility commitment process? How are they addressed?"),
            ("13", "Has team identified dependencies on external factors, such as suppliers or regulatory approvals, during the feasibility commitment?"),
            ("14", "Is there a plan in place for management of subcontractors (in-house resources / expertise, etc.)?"),
            ("15", "Can the product be manufactured without incurring any unusual costs for capital equipment / investment?"),
            ("16", "Can the product be manufactured without incurring any unusual costs for tooling?"),
            ("17", "Will required Tooling be made in-house or outsourced?"),
            ("18", "Can the product be manufactured without rework or offline processing?"),
            ("19", "Is Capacity analysis carried out and shows that adequate tooling capacity, equipment capacity, and machine loading is available to produce the product?"),
            ("20", "Does the supplier drawing require statistical process control on the product?"),
        ],
    },
    {
        "sop_code": "SOP_0703_F58",
        "title": "Checksheet - Design and Manufacturing Review (System)",
        "gate_number": 2,
        "checkpoint_key": "DESIGN_MFG_REVIEW_SYS",
        "items": [
            ("1", "Are mating interfaces, mounting clearances, and vehicle packaging zones verified in 3D CAD?"),
            ("2", "Are draft angles, wall thickness uniformity, parting lines, and gate locations validated via Moldflow/DFM?"),
            ("3", "Are material grades, color/grain specs, and Z-parts (bought-out child parts) approved?"),
            ("4", "Are poka-yoke (error-proofing) features incorporated into part geometry and assembly fixtures?"),
        ],
    },
    {
        "sop_code": "SOP_0703_F59",
        "title": "Checksheet - DFMEA (System)",
        "gate_number": 2,
        "checkpoint_key": "DFMEA_SYSTEM",
        "items": [
            ("1", "Does the System DFMEA cover all functional requirements, boundary diagrams, and P-diagrams?"),
            ("2", "Are all high-RPN / Action Priority (AP = High) failure modes mitigated with assigned owners and target dates?"),
            ("3", "Are Special Characteristics (SC / CC) flowed down from DFMEA to drawings and Control Plans?"),
        ],
    },
    {
        "sop_code": "SOP_0703_F60",
        "title": "Checksheet - Drawing and Specifications (System)",
        "gate_number": 2,
        "checkpoint_key": "DWG_SPEC_SYSTEM",
        "items": [
            ("1", "Are GD&T datum schemes aligned with vehicle assembly locators and checking fixture datums?"),
            ("2", "Are all tolerances realistic, achievable by process capability, and free of stack-up conflicts?"),
            ("3", "Are material, performance, environmental, and appearance standards explicitly referenced on the drawing?"),
        ],
    },
    {
        "sop_code": "SOP_0703_F61",
        "title": "Checksheet - DFMEA (Subsystem / Component)",
        "gate_number": 2,
        "checkpoint_key": "DFMEA_SUBSYSTEM",
        "items": [
            ("1", "Have child-part and sub-assembly failure modes (clips, adhesive tapes, brackets, paint adhesion) been analyzed?"),
            ("2", "Are preventive and detection design controls verified before tooling release?"),
        ],
    },
    {
        "sop_code": "SOP_0703_F62",
        "title": "Checksheet - Drawing and Specifications (Subsystem / Component)",
        "gate_number": 3,
        "checkpoint_key": "DWG_SPEC_SUBSYSTEM",
        "items": [
            ("1", "Are child-part and supplier drawings released under revision control and acknowledged by suppliers?"),
            ("2", "Are critical interface dimensions synchronized between system and component drawings?"),
        ],
    },
    {
        "sop_code": "SOP_0703_F63",
        "title": "Checksheet - DVP&R (Proto / DV / PV)",
        "gate_number": 3,
        "checkpoint_key": "DVP_R",
        "items": [
            ("1", "Are sample sizes, test standards, acceptance criteria, and test labs approved by the customer?"),
            ("2", "Have all DV (Design Verification) tests passed without structural, dimensional, or functional non-conformance?"),
            ("3", "Have all PV (Production Validation) tests from production tooling passed 100%?"),
        ],
    },
    {
        "sop_code": "SOP_0703_F64",
        "title": "Checksheet - Proto Build Control Plan",
        "gate_number": 3,
        "checkpoint_key": "PROTO_CONTROL_PLAN",
        "items": [
            ("1", "Does the Proto Control Plan cover all incoming, in-process, and final dimensional/functional checks?"),
            ("2", "Are CMM inspection reports and prototype build issue logs reviewed by the CFT?"),
        ],
    },
    {
        "sop_code": "SOP_0703_F65",
        "title": "Checksheet - Final PPAP & SOP Release Readiness",
        "gate_number": 4,
        "checkpoint_key": "FINAL_PPAP_RELEASE",
        "items": [
            ("1", "Is the complete PPAP warrant (PSW), MSA, Cpk study (>= 1.33), and IMDS approved by the customer?"),
            ("2", "Are Run@Rate / HVPT production trials completed at quoted line takt time?"),
            ("3", "Are all engineering drawings, BOMs, and SOPs handed over to plant quality and production teams?"),
        ],
    },
]


async def seed_apqp_templates(db: AsyncSession) -> None:
    """Idempotently populates standardized Uno Minda SOP Checksheet templates."""
    existing_templates = {
        t.sop_code: t
        for t in (
            await db.execute(
                select(ChecklistTemplate).options(selectinload(ChecklistTemplate.items))
            )
        )
        .scalars()
        .all()
    }

    for tpl_def in DEFAULT_CHECKLIST_TEMPLATES:
        sop_code = tpl_def["sop_code"]
        if sop_code not in existing_templates:
            template = ChecklistTemplate(
                sop_code=sop_code,
                title=tpl_def["title"],
                gate_number=tpl_def["gate_number"],
                checkpoint_key=tpl_def["checkpoint_key"],
                is_active=True,
            )
            for idx, (item_code, question_text) in enumerate(tpl_def["items"], start=1):
                template.items.append(
                    ChecklistTemplateItem(
                        item_code=item_code,
                        sort_order=idx,
                        question_text=question_text,
                        is_mandatory=True,
                    )
                )
            db.add(template)

    await db.commit()


async def bootstrap_project_cad_folders(
    db: AsyncSession,
    project: Project,
    created_by_id: uuid.UUID,
) -> None:
    """
    Auto-creates initial Product (Category: PRODUCT) and Child Part (Category: PART)
    folders in the CAD Vault from project.minda_product_names and project.customer_part_numbers.
    """
    product_names = [
        p.strip() for p in (project.minda_product_names or []) if p and p.strip()
    ]
    if not product_names:
        product_names = [f"{project.model_name} Main Assembly"]

    created_products: List[CadProduct] = []
    for idx, prod_name in enumerate(product_names, start=1):
        prod_code = f"PRD-{idx:03d}"
        cust_prod_no = (
            project.customer_product_names[idx - 1]
            if project.customer_product_names and len(project.customer_product_names) >= idx
            else None
        )
        folder_path = CloudinaryService.build_product_folder_path(
            plant_location=project.plant_location,
            project_code=project.project_code,
            product_code=prod_code,
            product_name=prod_name,
        )
        cad_prod = CadProduct(
            project_id=project.id,
            product_code=prod_code,
            product_name=prod_name,
            umkl_code=project.umkl_code,
            customer_product_number=cust_prod_no,
            cloudinary_folder_path=folder_path,
            created_by_id=created_by_id,
        )
        db.add(cad_prod)
        created_products.append(cad_prod)

    await db.flush()

    # Nest all customer_part_numbers as child PART folders under the primary Product
    primary_product = created_products[0]
    seen_parts: set[str] = set()
    for raw_part in project.customer_part_numbers or []:
        part_no = raw_part.strip().upper()
        if not part_no or part_no in seen_parts:
            continue
        seen_parts.add(part_no)

        part_folder = CloudinaryService.build_part_folder_path(
            product_folder_path=primary_product.cloudinary_folder_path,
            part_number=part_no,
            part_name=f"{part_no} Component",
        )
        db.add(
            CadPart(
                project_id=project.id,
                product_id=primary_product.id,
                part_number=part_no,
                part_name=f"{part_no} Component",
                part_type="3D_COMPONENT",
                cloudinary_folder_path=part_folder,
                assigned_engineer_id=project.responsible_dsn_id,
                created_by_id=created_by_id,
            )
        )

    await db.flush()


async def populate_project_defaults(
    db: AsyncSession,
    project: Project,
    created_by_id: uuid.UUID,
    revision_date: date | None = None,
) -> List[ProjectGate]:
    """
    Bootstraps a newly created Project with:
      1. All 4 Stage-Gates (Gate 1 IN_PROGRESS; Gates 2-4 LOCKED)
      2. Default DMP Activities across Gates 1-4
      3. Customer OTS & Minda Internal Milestone tracks
      4. Instantiated Quality Checksheets & open question rows from active templates
      5. Initial DMP Revision '01' (Initial Release)
      6. Initial Product & Child Part CAD Vault folder hierarchy
    """
    now = datetime.now(timezone.utc)
    rev_date = revision_date or now.date()

    # 1. Create the 4 sequential Gates
    gate_map: Dict[int, ProjectGate] = {}
    for g_def in APQP_GATES_DEFINITION:
        g_num = g_def["gate_number"]
        is_first = g_num == 1
        gate = ProjectGate(
            project_id=project.id,
            gate_number=g_num,
            gate_code=g_def["gate_code"],
            gate_name=g_def["gate_name"],
            status="IN_PROGRESS" if is_first else "LOCKED",
            rag_indicator="YELLOW" if is_first else "YELLOW",
            unlocked_at=now if is_first else None,
        )
        db.add(gate)
        gate_map[g_num] = gate

    await db.flush()

    # 2. Populate Default DMP Activities per Gate
    for g_num, activities in DEFAULT_DMP_ACTIVITIES.items():
        target_gate = gate_map[g_num]
        for act in activities:
            db.add(
                DMPActivity(
                    project_id=project.id,
                    gate_id=target_gate.id,
                    serial_no=act["serial_no"],
                    apqp_sno=act["apqp_sno"],
                    activity_name=act["activity_name"],
                    is_applicable=True,
                    is_mandatory=act["is_mandatory"],
                    owner_user_id=project.responsible_dsn_id,
                    status="NOT_STARTED",
                )
            )

    # 3. Populate Customer OTS & Minda Internal Milestones
    for ms in DEFAULT_MILESTONES:
        db.add(
            ProjectMilestone(
                project_id=project.id,
                track=ms["track"],
                milestone_code=ms["milestone_code"],
                milestone_label=ms["milestone_label"],
                status="PENDING",
            )
        )

    # 4. Instantiate Quality Checksheets from Active Templates
    templates_stmt = (
        select(ChecklistTemplate)
        .options(selectinload(ChecklistTemplate.items))
        .where(ChecklistTemplate.is_active.is_(True))
        .order_by(ChecklistTemplate.gate_number.asc(), ChecklistTemplate.sop_code.asc())
    )
    active_templates = (await db.execute(templates_stmt)).scalars().all()
    primary_part_ref = (
        project.customer_part_numbers[0] if project.customer_part_numbers else None
    )

    for tpl in active_templates:
        target_gate = gate_map.get(tpl.gate_number)
        if not target_gate:
            continue

        proj_chk = ProjectChecklist(
            project_id=project.id,
            gate_id=target_gate.id,
            template_id=tpl.id,
            sop_code=tpl.sop_code,
            title=tpl.title,
            checkpoint_key=tpl.checkpoint_key,
            part_number_ref=primary_part_ref,
            rev_no="01",
            status="IN_PROGRESS",
        )
        db.add(proj_chk)
        await db.flush()

        for item in tpl.items:
            db.add(
                ChecklistResponse(
                    checklist_id=proj_chk.id,
                    item_code=item.item_code,
                    sort_order=item.sort_order,
                    question_text=item.question_text,
                    status="OPEN",
                )
            )

    # 5. Record Initial DMP Revision '01'
    db.add(
        DMPRevision(
            project_id=project.id,
            revision_number="01",
            revision_note="Initial Release",
            revision_date=rev_date,
            prepared_by_id=created_by_id,
            snapshot_data={
                "project_code": project.project_code,
                "customer_name": project.customer_name,
                "model_name": project.model_name,
                "customer_part_numbers": project.customer_part_numbers,
                "plant_location": project.plant_location,
            },
        )
    )

    # 6. Auto-initialize Product & Child Part CAD Vault folders
    await bootstrap_project_cad_folders(db, project, created_by_id)

    await db.flush()
    return [gate_map[i] for i in (1, 2, 3, 4)]
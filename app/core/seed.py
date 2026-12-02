import logging
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import get_password_hash
from app.models.employee import WorkShift
from app.models.identity import Permission, Role, User

logger = logging.getLogger(__name__)

DEFAULT_PERMISSIONS = [
    # Identity, RBAC & Hierarchy
    ("users:read", "iam", "View employee directory, roles, and hierarchy"),
    ("users:manage", "iam", "Onboard users, toggle status, assign roles, reset passwords"),
    ("roles:manage", "iam", "Create custom roles and map granular permissions"),
    ("teams:manage", "iam", "Create and manage Cross-Functional Teams (CFT)"),
    # APQP Projects, DMP, Checksheets & Gates
    ("project:create", "apqp", "Initialize new APQP customer programs (Admin / Superadmin only)"),
    ("project:read", "apqp", "View projects, DMP schedules, and checksheets"),
    ("dmp:write", "dmp", "Fill DMP planned dates (Admin) or execute assigned project actuals (Engineer)"),
    ("dmp:plan_approve", "dmp", "Approve and lock the final planned DMP baseline (Superadmin)"),
    ("checklist:review", "checklist", "Conduct NPC reviews and log/close observations"),
    ("gate:approve_admin1", "gates", "Apply primary Admin 1 / Upline digital sign-off for gate release"),
    ("gate:approve_admin2", "gates", "Apply final Admin 2 digital sign-off for gate release"),
    ("dashboard:view", "dashboard", "Access executive Master Matrix RAG dashboard"),
    # CAD & Engineering Document Vault (Product -> Part Hierarchy)
    ("cad:read", "cad", "Browse Product/Part CAD folders and download signed engineering files"),
    ("cad:upload", "cad", "Create Product/Part folders and upload CAD revisions"),
    ("cad:approve", "cad", "Release, lock, or mark CAD revisions as obsolete"),
    ("cad:delete", "cad", "Delete draft or obsolete CAD files from vault and Cloudinary"),
]

ROLE_PERMISSION_MAP = {
    "SUPER_ADMIN": [p[0] for p in DEFAULT_PERMISSIONS],
    "ADMIN_1": [
        "users:read",
        "users:manage",
        "teams:manage",
        "project:create",
        "project:read",
        "dmp:write",
        "checklist:review",
        "gate:approve_admin1",
        "dashboard:view",
        "cad:read",
        "cad:upload",
        "cad:approve",
        "cad:delete",
    ],
    "ADMIN_2": [
        "users:read",
        "project:read",
        "gate:approve_admin2",
        "dashboard:view",
        "cad:read",
        "cad:approve",
    ],
    "REVIEWER_NPC": [
        "project:read",
        "checklist:review",
        "dashboard:view",
        "cad:read",
        "cad:upload",
    ],
    "DESIGN_ENGINEER": [
        "project:read",
        "dmp:write",
        "dashboard:view",
        "cad:read",
        "cad:upload",
    ],
    "MANAGEMENT": [
        "project:read",
        "dashboard:view",
        "cad:read",
    ],
}

DEFAULT_WORK_SHIFTS = [
    ("General Shift", "09:00", "18:00", "ALL"),
    ("Shift A", "06:00", "14:30", "ALL"),
    ("Shift B", "14:30", "23:00", "ALL"),
]


async def seed_default_shifts(db: AsyncSession) -> dict[str, WorkShift]:
    """Idempotently populates default Uno Minda plant work shifts."""
    existing_shifts = {
        s.name: s for s in (await db.execute(select(WorkShift))).scalars().all()
    }

    for shift_name, start_time, end_time, plant_loc in DEFAULT_WORK_SHIFTS:
        if shift_name not in existing_shifts:
            shift = WorkShift(
                name=shift_name,
                start_time=start_time,
                end_time=end_time,
                plant_location=plant_loc,
                is_active=True,
            )
            db.add(shift)
            existing_shifts[shift_name] = shift

    await db.flush()
    return existing_shifts


async def seed_initial_rbac(db: AsyncSession) -> None:
    """Idempotently populates default permissions, roles, shifts, and bootstrap Super Admin."""
    existing_perms = {
        p.code: p for p in (await db.execute(select(Permission))).scalars().all()
    }

    for code, module, desc in DEFAULT_PERMISSIONS:
        if code not in existing_perms:
            perm = Permission(code=code, module=module, description=desc)
            db.add(perm)
            existing_perms[code] = perm

    await db.flush()

    existing_roles = {
        r.name: r for r in (await db.execute(select(Role))).scalars().all()
    }

    for role_name, perm_codes in ROLE_PERMISSION_MAP.items():
        mapped_perms = [existing_perms[c] for c in perm_codes if c in existing_perms]
        if role_name not in existing_roles:
            role = Role(
                name=role_name,
                description=f"Uno Minda system role: {role_name}",
                is_system_role=True,
                permissions=mapped_perms,
            )
            db.add(role)
            existing_roles[role_name] = role
        else:
            existing_roles[role_name].permissions = mapped_perms

    shifts_by_name = await seed_default_shifts(db)
    general_shift = shifts_by_name.get("General Shift")

    bootstrap_admin = (
        await db.execute(select(User).where(User.employee_id == "UM0001"))
    ).scalar_one_or_none()

    if not bootstrap_admin:
        db.add(
            User(
                employee_id="UM0001",
                email="admin@unominda.com",
                full_name="System Super Admin",
                hashed_password=get_password_hash("Admin@1234"),
                plant_location="ALL",
                department="Corporate Engineering IT",
                designation="System Owner",
                employment_type="PERMANENT",
                work_location="Corporate HQ - Manesar",
                shift_id=general_shift.id if general_shift else None,
                role_id=existing_roles["SUPER_ADMIN"].id,
                must_change_password=False,
            )
        )
        logger.info("Seeded bootstrap Super Admin (UM0001 / admin@unominda.com).")
    elif bootstrap_admin.shift_id is None and general_shift:
        bootstrap_admin.shift_id = general_shift.id

    await db.commit()
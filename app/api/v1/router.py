from fastapi import APIRouter
from app.api.v1.endpoints import (
    activities,
    admin,
    auth,
    cad_storage,
    checklists,
    dashboard,
    dmp,
    employees,
    gates,
    imports,
    observations,
    projects,
    reports,
    requirements,
    users,
)
from app.api.v1.endpoints import (
    activities,
    admin,
    auth,
    cad_storage,
    checklists,
    dashboard,
    dmp,
    employees,
    gates,
    imports,
    lab,
    observations,
    projects,
    reports,
    requirements,
    users,
)

api_router = APIRouter()
api_router.include_router(auth.router)
api_router.include_router(users.router)
api_router.include_router(admin.router)
api_router.include_router(employees.router)
api_router.include_router(projects.router)
api_router.include_router(requirements.router)
api_router.include_router(dmp.router)
api_router.include_router(activities.router)
api_router.include_router(checklists.router)
api_router.include_router(observations.router)
api_router.include_router(gates.router)
api_router.include_router(dashboard.router)
api_router.include_router(reports.router)
api_router.include_router(imports.router)
api_router.include_router(cad_storage.router)
api_router.include_router(lab.router)
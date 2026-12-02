from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

import app.models  # noqa: F401 - Ensures all SQLAlchemy models are registered on Base.metadata
from app.api.v1.router import api_router
from app.core.apqp_templates import seed_apqp_templates
from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.core.redis import close_redis
from app.core.seed import seed_initial_rbac


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with AsyncSessionLocal() as session:
        await seed_initial_rbac(session)
        await seed_apqp_templates(session)

    yield

    await close_redis()


app = FastAPI(
    title=settings.PROJECT_NAME,
    description="Uno Minda Enterprise APQP, Gatekeeper, DMP & Quality Checksheet API",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "https://unominda-apqp-test.vercel.app",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def attach_rate_limit_headers(request: Request, call_next):
    response = await call_next(request)
    headers = getattr(request.state, "rate_limit_headers", None)
    if headers:
        for key, value in headers.items():
            response.headers[key] = value
    return response


app.include_router(api_router, prefix=settings.API_V1_STR)


@app.get("/health", tags=["System"])
async def health_check():
    return {
        "status": "active",
        "phase_2_iam_rbac": "online",
        "gate_rules": "enforced",
    }
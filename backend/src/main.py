"""
Clarium - RegTech Compliance Module
FastAPI application entry point.
"""

import asyncio
import hmac
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import select

from .config import settings
from .database import AsyncSessionLocal, init_db
from .middleware.metrics import MetricsMiddleware
from .middleware.rate_limit import RateLimitMiddleware
from .models import PEPEntry
from .routers import admin, aml, audit, kyc, rules, webhooks
from .services import metrics
from .services.rule_engine import get_rule_engine
from .services.sanctions import list_status

logging.basicConfig(level=settings.log_level)
logger = logging.getLogger("clarium")


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Starting Clarium API...")
    await init_db()
    if not get_rule_engine().get(settings.default_jurisdiction):
        raise RuntimeError(
            "Rules for DEFAULT_JURISDICTION are missing, invalid or not approved "
            "(see rules/COMPLIANCE_REVIEW.md)"
        )
    async with AsyncSessionLocal() as db:
        if not await db.scalar(select(PEPEntry.id).limit(1)):
            logger.warning("The PEP list is empty: PEP screening will match nobody")
    sanctions = await asyncio.to_thread(list_status)
    if not sanctions["required"]:
        logger.warning("Sanctions screening is off: applicants are not screened")
    elif sanctions["status"] != "ok":
        logger.error(
            "Sanctions list %s: no applicant will be verified automatically. %s",
            sanctions["status"],
            sanctions["message"],
        )
    yield
    logger.info("Clarium API shutdown.")


app = FastAPI(
    title="Clarium - RegTech Compliance Module",
    description=(
        "KYC pipeline, AML transaction monitoring, tamper evident audit trail, "
        "jurisdiction rule engine, and webhook notifications."
    ),
    version="0.2.0",
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
)

# The last middleware added is outermost: CORS must also wrap 429 responses.
app.add_middleware(RateLimitMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(MetricsMiddleware)

# -- Routers -------------------------------------------------------------------
app.include_router(kyc.router, prefix="/kyc", tags=["KYC"])
app.include_router(aml.router, prefix="/aml", tags=["AML"])
app.include_router(audit.router, prefix="/audit", tags=["Audit Trail"])
app.include_router(webhooks.router, prefix="/webhooks", tags=["Webhooks"])
app.include_router(rules.router, prefix="/rules", tags=["Jurisdiction Rules"])
app.include_router(admin.router, prefix="/admin", tags=["Admin"])


@app.get("/health", tags=["System"])
async def health():
    return {"status": "ok", "service": "clarium", "version": "0.2.0"}


@app.get("/metrics", include_in_schema=False)
async def prometheus_metrics(request: Request):
    """For Prometheus. Disabled unless METRICS_TOKEN is set."""
    if not settings.metrics_token:
        raise HTTPException(404)
    supplied = request.headers.get("Authorization", "").encode()
    if not hmac.compare_digest(supplied, f"Bearer {settings.metrics_token}".encode()):
        raise HTTPException(401)
    body, content_type = metrics.render()
    return Response(body, media_type=content_type)


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.error(f"Unhandled exception: {exc}", exc_info=True)
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})

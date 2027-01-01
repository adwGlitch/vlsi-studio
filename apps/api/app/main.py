"""FastAPI application factory for VLSI Studio."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from sqlalchemy import select

from app.config import get_settings
from app.database import get_session_factory
from app.errors import register_exception_handlers
from app.logging import configure_logging
from app.middleware.request_context import RequestContextMiddleware
from app.models import PdkConfiguration
from app.routes import (
    auth,
    dashboard,
    files,
    health,
    jobs,
    organizations,
    pdks,
    projects,
    revisions,
    workers,
    ws,
)

logger = logging.getLogger("vlsi.api")


def seed_platform_pdks() -> None:
    """Seed open-source platform PDK metadata idempotently."""
    db = get_session_factory()()
    try:
        existing = db.execute(
            select(PdkConfiguration).where(
                PdkConfiguration.organization_id.is_(None),
                PdkConfiguration.slug == "sky130_fd_sc_hd",
            )
        ).scalar_one_or_none()
        if existing is None:
            db.add(
                PdkConfiguration(
                    organization_id=None,
                    name="SkyWater SKY130 HD",
                    slug="sky130_fd_sc_hd",
                    process_node_nm=130,
                    version="rolling-apache-2.0",
                    source_repo="https://github.com/google/skywater-pdk-libs-sky130_fd_sc_hd",
                    license_spdx="Apache-2.0",
                    is_private=False,
                    is_local_only=False,
                    config_json={
                        "target_milestone": "M4",
                        "notes": (
                            "Open-source baseline technology library metadata (not mounted in M1)."
                        ),
                    },
                )
            )
            db.commit()
    except Exception as exc:
        logger.debug("Skipping PDK seed (tables may not be migrated yet): %s", type(exc).__name__)
        db.rollback()
    finally:
        db.close()


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    configure_logging(settings.log_level)
    logger.info("Starting %s v%s (env=%s)", settings.app_name, settings.app_version, settings.env)
    seed_platform_pdks()
    yield
    logger.info("Shutting down %s", settings.app_name)


def create_app() -> FastAPI:
    settings = get_settings()
    is_production = settings.env == "production"
    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description=(
            "VLSI Studio control-plane API (Milestone M1 Foundation): "
            "auth, multi-tenant projects, immutable design revisions, object storage, "
            "job orchestration, hybrid workers, and real-time updates."
        ),
        openapi_url=None if is_production else f"{settings.api_prefix}/openapi.json",
        docs_url=None if is_production else f"{settings.api_prefix}/docs",
        redoc_url=None if is_production else f"{settings.api_prefix}/redoc",
        lifespan=lifespan,
    )

    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "X-Requested-With"],
        expose_headers=["X-Request-ID", "X-Content-SHA256", "X-Idempotent-Replay"],
    )
    if settings.env != "test":
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.trusted_hosts)

    register_exception_handlers(app)

    prefix = settings.api_prefix
    app.include_router(health.router, prefix=prefix)
    app.include_router(auth.router, prefix=prefix)
    app.include_router(organizations.router, prefix=prefix)
    app.include_router(pdks.router, prefix=prefix)
    app.include_router(projects.router, prefix=prefix)
    app.include_router(revisions.router, prefix=prefix)
    app.include_router(files.router, prefix=prefix)
    app.include_router(jobs.router, prefix=prefix)
    app.include_router(workers.router, prefix=prefix)
    app.include_router(dashboard.router, prefix=prefix)
    app.include_router(ws.router, prefix=prefix)

    return app


app = create_app()

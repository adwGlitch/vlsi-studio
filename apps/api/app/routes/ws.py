"""Authenticated WebSocket endpoints streaming real-time job and worker updates."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_session_factory
from app.models import EdaJob, OrganizationMember, Project, Role, User
from app.security.rbac import get_project_role, has_min_role
from app.security.tokens import decode_access_token
from app.services.event_bus import event_bus, job_channel, org_channel, project_channel

router = APIRouter(prefix="/ws", tags=["realtime"])


def _authenticate_ws(websocket: WebSocket, db: Session) -> User | None:
    settings = get_settings()
    origin = websocket.headers.get("origin")
    if origin and origin not in settings.cors_origins:
        return None
    token = websocket.cookies.get(settings.access_cookie_name)
    if not token:
        return None
    payload = decode_access_token(token, settings)
    if payload is None:
        return None
    try:
        user_id = uuid.UUID(str(payload["sub"]))
    except ValueError:
        return None
    user = db.get(User, user_id)
    if user is None or not user.is_active:
        return None
    return user


@router.websocket("/jobs/{job_id}")
async def job_stream(websocket: WebSocket, job_id: str) -> None:
    db = get_session_factory()()
    try:
        user = _authenticate_ws(websocket, db)
        if user is None:
            await websocket.close(code=4401, reason="Unauthorized")
            return
        try:
            job_uuid = uuid.UUID(job_id)
        except ValueError:
            await websocket.close(code=4400, reason="Invalid job ID")
            return

        job = db.get(EdaJob, job_uuid)
        if job is None:
            await websocket.close(code=4404, reason="Job not found")
            return
        project = db.get(Project, job.project_id)
        if project is None or not has_min_role(get_project_role(db, project, user.id), Role.VIEWER):
            await websocket.close(code=4403, reason="Forbidden")
            return
    finally:
        db.close()

    await websocket.accept()
    try:
        async for message in event_bus.subscribe([job_channel(job_id)]):
            await websocket.send_json(message)
    except WebSocketDisconnect:
        return


@router.websocket("/events")
async def org_events_stream(websocket: WebSocket) -> None:
    db = get_session_factory()()
    try:
        user = _authenticate_ws(websocket, db)
        if user is None:
            await websocket.close(code=4401, reason="Unauthorized")
            return
        org_ids = list(
            db.execute(
                select(OrganizationMember.organization_id).where(
                    OrganizationMember.user_id == user.id
                )
            )
            .scalars()
            .all()
        )
        authorized_projects: list[Project] = []
        if org_ids:
            projects = (
                db.execute(select(Project).where(Project.organization_id.in_(org_ids)))
                .scalars()
                .all()
            )
            authorized_projects = [
                p for p in projects if get_project_role(db, p, user.id) is not None
            ]
    finally:
        db.close()

    channels = [
        *[org_channel(str(oid)) for oid in org_ids],
        *[project_channel(str(p.id)) for p in authorized_projects],
        "vlsi:system:workers",
    ]
    await websocket.accept()
    try:
        async for message in event_bus.subscribe(channels):
            await websocket.send_json(message)
    except WebSocketDisconnect:
        return

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlmodel.ext.asyncio.session import AsyncSession

from ..database import get_session
from ..schemas import (
    CommandRequest,
    CommandResultResponse,
    MultiCommandRequest,
    MultiCommandResultResponse,
)
from ..services import get_pod, list_commands, run_command_on_many, run_command_on_pod

router = APIRouter(tags=["commands"])

DBSession = Annotated[AsyncSession, Depends(get_session)]


@router.post(
    "/pods/{alias}/exec",
    response_model=CommandResultResponse,
    status_code=status.HTTP_200_OK,
)
async def exec_on_pod(alias: str, req: CommandRequest, session: DBSession) -> CommandResultResponse:
    """Execute a shell command on a single pod and return the result."""
    record = await get_pod(alias, session)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"Pod {alias!r} not found"
        )
    try:
        return await run_command_on_pod(record, req, session)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc


@router.post(
    "/exec",
    response_model=MultiCommandResultResponse,
    status_code=status.HTTP_200_OK,
)
async def exec_on_many(req: MultiCommandRequest, session: DBSession) -> MultiCommandResultResponse:
    """Fan-out a shell command to multiple pods concurrently."""
    return await run_command_on_many(req, session)


@router.get(
    "/commands",
    response_model=list[CommandResultResponse],
)
async def get_command_history(
    session: DBSession,
    pod_alias: str | None = None,
    limit: int = 100,
) -> list[CommandResultResponse]:
    """Retrieve command execution history, optionally filtered by pod alias."""
    records = await list_commands(session, pod_alias=pod_alias, limit=limit)
    return [CommandResultResponse.model_validate(r) for r in records]


@router.get(
    "/pods/{alias}/commands",
    response_model=list[CommandResultResponse],
)
async def get_pod_command_history(
    alias: str,
    session: DBSession,
    limit: int = 100,
) -> list[CommandResultResponse]:
    """Retrieve command execution history for a specific pod."""
    record = await get_pod(alias, session)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"Pod {alias!r} not found"
        )
    records = await list_commands(session, pod_alias=alias, limit=limit)
    return [CommandResultResponse.model_validate(r) for r in records]

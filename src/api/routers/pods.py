from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlmodel.ext.asyncio.session import AsyncSession

from ..database import get_session
from ..schemas import PodCreate, PodResponse, PodUpdate
from ..services import create_pod, delete_pod, get_pod, list_pods, update_pod

router = APIRouter(prefix="/pods", tags=["pods"])

DBSession = Annotated[AsyncSession, Depends(get_session)]


@router.get("/", response_model=list[PodResponse])
async def list_pods_endpoint(session: DBSession) -> list[PodResponse]:
    """List all registered pods."""
    records = await list_pods(session)
    return [PodResponse.model_validate(r) for r in records]


@router.post("/", response_model=PodResponse, status_code=status.HTTP_201_CREATED)
async def create_pod_endpoint(data: PodCreate, session: DBSession) -> PodResponse:
    """Register a new pod."""
    existing = await get_pod(data.alias, session)
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Pod with alias {data.alias!r} already exists",
        )
    record = await create_pod(data, session)
    return PodResponse.model_validate(record)


@router.get("/{alias}", response_model=PodResponse)
async def get_pod_endpoint(alias: str, session: DBSession) -> PodResponse:
    """Get a pod by alias."""
    record = await get_pod(alias, session)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"Pod {alias!r} not found"
        )
    return PodResponse.model_validate(record)


@router.patch("/{alias}", response_model=PodResponse)
async def update_pod_endpoint(alias: str, data: PodUpdate, session: DBSession) -> PodResponse:
    """Update a pod's connection details."""
    record = await get_pod(alias, session)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"Pod {alias!r} not found"
        )
    updated = await update_pod(record, data, session)
    return PodResponse.model_validate(updated)


@router.get("/{alias}/url", response_model=dict)
async def get_pod_url_endpoint(alias: str, session: DBSession) -> dict:
    """Return the raw WebSocket URL for a pod."""
    record = await get_pod(alias, session)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"Pod {alias!r} not found"
        )
    return {"alias": record.alias, "url": record.url}


@router.delete("/{alias}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_pod_endpoint(alias: str, session: DBSession) -> None:
    """Unregister a pod."""
    record = await get_pod(alias, session)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"Pod {alias!r} not found"
        )
    await delete_pod(record, session)

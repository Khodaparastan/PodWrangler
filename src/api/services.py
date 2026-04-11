from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from uuid import UUID

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

import podwrangler as pw
from podwrangler.providers import KubernetesProvider, PlainTTYProvider

from .config import settings
from .database import engine
from .db_models import CommandRecord, PodRecord
from .schemas import (
    CommandRequest,
    CommandResultResponse,
    MultiCommandRequest,
    MultiCommandResultResponse,
    PodCreate,
    PodErrorResponse,
    PodUpdate,
)

# ── Provider factory ──────────────────────────────────────────────────────────


def _make_provider(provider_name: str) -> pw.providers.ProviderSpec:
    if provider_name == "plaintty":
        return PlainTTYProvider()
    if provider_name == "kubernetes":
        # host is embedded in the URL; KubernetesProvider.parse_url handles it
        return KubernetesProvider(host="placeholder")
    raise ValueError(f"Unknown provider: {provider_name!r}")


# ── Pod CRUD ──────────────────────────────────────────────────────────────────


async def create_pod(data: PodCreate, session: AsyncSession) -> PodRecord:
    record = PodRecord(
        alias=data.alias,
        provider_name=data.provider_name,
        url=data.url,
        token=data.token,
        namespace=data.namespace,
        insecure=data.insecure,
    )
    session.add(record)
    await session.commit()
    await session.refresh(record)
    return record


async def list_pods(session: AsyncSession) -> list[PodRecord]:
    result = await session.exec(select(PodRecord))
    return list(result.all())


async def get_pod(alias: str, session: AsyncSession) -> PodRecord | None:
    result = await session.exec(select(PodRecord).where(PodRecord.alias == alias))
    return result.first()


async def get_pod_by_id(pod_id: UUID, session: AsyncSession) -> PodRecord | None:
    result = await session.exec(select(PodRecord).where(PodRecord.id == pod_id))
    return result.first()


async def update_pod(record: PodRecord, data: PodUpdate, session: AsyncSession) -> PodRecord:
    if data.url is not None:
        record.url = data.url
    if data.token is not None:
        record.token = data.token
    if data.namespace is not None:
        record.namespace = data.namespace
    if data.insecure is not None:
        record.insecure = data.insecure
    record.updated_at = datetime.now(UTC)
    session.add(record)
    await session.commit()
    await session.refresh(record)
    return record


async def delete_pod(record: PodRecord, session: AsyncSession) -> None:
    await session.delete(record)
    await session.commit()


# ── Command execution ─────────────────────────────────────────────────────────


async def run_command_on_pod(
    record: PodRecord,
    req: CommandRequest,
    session: AsyncSession,
) -> CommandResultResponse:
    provider = _make_provider(record.provider_name)
    endpoint = pw.PodEndpoint.from_url(record.url, provider)
    # Override token if one was stored separately (e.g. Kubernetes bearer token)
    if record.token:
        from pydantic import SecretStr

        endpoint = endpoint.model_copy(update={"token": SecretStr(record.token)})

    pod_session = pw.PodSession(
        endpoint,
        namespace=record.namespace,
        connect_timeout=settings.connect_timeout,
        insecure=record.insecure,
    )

    async with pod_session:
        result = await pod_session.run(
            req.command,
            timeout=req.timeout,
            check=req.check,
        )

    cmd_record = CommandRecord(
        pod_alias=record.alias,
        command=result.command,
        output=result.output,
        exit_code=result.exit_code,
        succeeded=result.succeeded,
    )
    session.add(cmd_record)
    await session.commit()
    await session.refresh(cmd_record)
    return CommandResultResponse.model_validate(cmd_record)


async def run_command_on_many(
    req: MultiCommandRequest,
    db_session: AsyncSession,
) -> MultiCommandResultResponse:
    """Fan-out a command to multiple pods concurrently."""

    async def _run_one(alias: str) -> CommandResultResponse | PodErrorResponse:
        async with AsyncSession(engine) as session:
            record = await get_pod(alias, session)
            if record is None:
                return PodErrorResponse(pod_alias=alias, error=f"Pod {alias!r} not found")
            try:
                return await run_command_on_pod(
                    record,
                    CommandRequest(
                        command=req.command,
                        timeout=req.timeout,
                        check=req.check,
                    ),
                    session,
                )
            except Exception as exc:
                return PodErrorResponse(pod_alias=alias, error=str(exc))

    outcomes = await asyncio.gather(*[_run_one(a) for a in req.aliases])

    results: list[CommandResultResponse] = []
    errors: list[PodErrorResponse] = []
    for outcome in outcomes:
        if isinstance(outcome, PodErrorResponse):
            errors.append(outcome)
        else:
            results.append(outcome)

    return MultiCommandResultResponse(results=results, errors=errors)


# ── Command history ───────────────────────────────────────────────────────────


async def list_commands(
    session: AsyncSession,
    pod_alias: str | None = None,
    limit: int = 100,
) -> list[CommandRecord]:
    stmt = select(CommandRecord).order_by(CommandRecord.executed_at.desc()).limit(limit)
    if pod_alias is not None:
        stmt = stmt.where(CommandRecord.pod_alias == pod_alias)
    result = await session.exec(stmt)
    return list(result.all())

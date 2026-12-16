"""Single-slot, timed execution for CPU-heavy forensic jobs."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from functools import partial
from typing import TypeVar

from fastapi import Depends, HTTPException

T = TypeVar("T")
HEAVY_JOB_TIMEOUT_SECONDS = 300
_HEAVY_JOB_SLOT = asyncio.Semaphore(1)


class HeavyJobSlot:
    def __init__(self) -> None:
        self._deferred_release = False

    async def run_sync(
        self,
        function: Callable[..., T],
        *args: object,
        timeout_seconds: float | None = None,
        **kwargs: object,
    ) -> T:
        timeout_seconds = (
            HEAVY_JOB_TIMEOUT_SECONDS
            if timeout_seconds is None
            else timeout_seconds
        )
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be greater than zero.")
        task = asyncio.create_task(
            asyncio.to_thread(partial(function, *args, **kwargs))
        )
        self._deferred_release = True
        task.add_done_callback(_release_slot_after_task)
        try:
            return await asyncio.wait_for(
                asyncio.shield(task),
                timeout=timeout_seconds,
            )
        except TimeoutError as exc:
            raise HTTPException(
                status_code=504,
                detail="Forensic job exceeded the execution time limit.",
            ) from exc


def _release_slot_after_task(task: asyncio.Task[T]) -> None:
    try:
        task.exception()
    except asyncio.CancelledError:
        pass
    _HEAVY_JOB_SLOT.release()


async def require_heavy_job_slot() -> AsyncIterator[HeavyJobSlot]:
    if _HEAVY_JOB_SLOT.locked():
        raise HTTPException(
            status_code=429,
            detail="Another forensic job is running. Retry after it completes.",
            headers={"Retry-After": "5"},
        )
    await _HEAVY_JOB_SLOT.acquire()
    slot = HeavyJobSlot()
    try:
        yield slot
    finally:
        if not slot._deferred_release:
            _HEAVY_JOB_SLOT.release()

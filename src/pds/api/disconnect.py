import asyncio
import contextlib
from collections.abc import Coroutine
from typing import Any

from fastapi import Request


class ClientGone(Exception):
    pass


async def _gone(request: Request) -> None:
    while (await request.receive())["type"] != "http.disconnect":
        continue


async def while_connected[T](request: Request, work: Coroutine[Any, Any, T]) -> T:
    task = asyncio.create_task(work)
    gone = asyncio.create_task(_gone(request))
    try:
        await asyncio.wait({task, gone}, return_when=asyncio.FIRST_COMPLETED)
        if not task.done():
            raise ClientGone
        return task.result()
    finally:
        gone.cancel()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task

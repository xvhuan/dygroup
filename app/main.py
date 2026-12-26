import asyncio
import json
import logging
import os
import secrets
import time
from typing import Literal
from contextlib import asynccontextmanager, suppress
from uuid import uuid4

import uvicorn
from fastapi import Depends, FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from app.errors import channel_code

MODEL = "douyin-group-assistant"
diagnostics = logging.getLogger("dygroup.channel")


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["user"]
    content: str = Field(min_length=1, pattern=r"\S")


class Chat(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str
    messages: list[Message] = Field(min_length=1, max_length=1)
    stream: bool = Field(default=False, strict=True)


class Failure(Exception):
    def __init__(self, status, code):
        self.status = status
        self.code = code


def gateway(ask, key, timeout=60, queue_size=4, warm=None):
    if not key.strip() or timeout <= 0 or queue_size < 0:
        raise ValueError("Invalid API_KEY, TIMEOUT or QUEUE_SIZE")
    expected = f"Bearer {key}".encode()
    lock = asyncio.Lock()
    admitted = 0
    pending = set()

    async def maintain():
        while True:
            await asyncio.sleep(45)
            if not admitted:
                async with lock:
                    try:
                        await asyncio.to_thread(warm)
                    except Exception as error:
                        diagnostics.warning("IM keepalive: %s", channel_code(error, type(error).__name__))

    @asynccontextmanager
    async def lifespan(app):
        if warm:
            await asyncio.to_thread(warm)
            keeper = asyncio.create_task(maintain())
        try:
            yield
        finally:
            if warm:
                keeper.cancel()
                with suppress(asyncio.CancelledError):
                    await keeper

    async def authenticate(authorization: str = Header("")):
        if not secrets.compare_digest(authorization.encode(), expected):
            raise Failure(401, "invalid_api_key")

    api = FastAPI(dependencies=[Depends(authenticate)], lifespan=lifespan, docs_url=None,
                  redoc_url=None, openapi_url=None)

    @api.exception_handler(Failure)
    @api.exception_handler(RequestValidationError)
    async def error(request: Request, exc):
        if isinstance(exc, RequestValidationError):
            exc = Failure(400, "invalid_request")
        kind = "server_error" if exc.status >= 500 else "invalid_request_error"
        return JSONResponse({"error": {"message": exc.code, "type": kind,
                                       "code": exc.code}}, status_code=exc.status)

    @api.get("/v1/models")
    async def models():
        return {"object": "list", "data": [{"id": MODEL, "object": "model",
                "created": 0, "owned_by": "dygroup"}]}

    @api.post("/v1/chat/completions")
    async def complete(chat: Chat):
        nonlocal admitted
        if chat.model != MODEL:
            raise Failure(404, "model_not_found")
        if admitted >= queue_size + 1:
            raise Failure(429, "queue_full")
        admitted += 1
        meta = {"id": f"chatcmpl-{uuid4().hex}", "created": int(time.time()), "model": MODEL}
        prompt = chat.messages[0].content
        timings = []

        async def run(emit=None):
            nonlocal admitted
            def sent():
                timings.append(f"send;dur={(time.monotonic() - started) * 1000:.1f}")

            try:
                async with lock:
                    started = time.monotonic()
                    work = ask(prompt, emit, sent) if emit else ask(prompt)
                    return await asyncio.wait_for(work, timeout)
            except asyncio.TimeoutError:
                diagnostics.warning("IM assistant_timeout")
                raise Failure(504, "assistant_timeout")
            except Exception as error:
                code = channel_code(error, "assistant_unavailable")
                diagnostics.warning("IM %s %s", code, type(error).__name__)
                raise Failure(502, code) from None
            finally:
                admitted -= 1

        if chat.stream:
            events = asyncio.Queue()

            async def produce():
                try:
                    await run(events.put_nowait)
                except Failure as exc:
                    events.put_nowait(exc)
                finally:
                    events.put_nowait(None)

            task = asyncio.create_task(produce())
            pending.add(task)
            task.add_done_callback(pending.discard)
            first = await events.get()
            if isinstance(first, Failure):
                raise first
            return StreamingResponse(stream_events(meta, first, events),
                                     media_type="text/event-stream",
                                     headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no",
                                              "Server-Timing": ", ".join(timings)})
        answer = await run()
        return {**meta, "object": "chat.completion", "choices": [
                    {"index": 0, "message": {"role": "assistant", "content": answer},
                     "finish_reason": "stop"}]}

    return api


async def stream_events(meta, item, events):
    def chunk(delta, finish=None):
        data = {**meta, "object": "chat.completion.chunk",
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
        return "data: " + json.dumps(data, ensure_ascii=False) + "\n\n"

    yield chunk({"role": "assistant"})
    while item is not None:
        if isinstance(item, Failure):
            yield "data: " + json.dumps({"error": {"message": item.code, "code": item.code}}) + "\n\n"
            return
        for offset in range(0, len(item), 8):
            yield chunk({"content": item[offset:offset + 8]})
        item = await events.get()
    yield chunk({}, "stop")
    yield "data: [DONE]\n\n"


if __name__ == "__main__":
    from logging.handlers import RotatingFileHandler
    from app.douyin import connect

    ask = connect()
    handler = RotatingFileHandler(".state/channel.log", maxBytes=65536, backupCount=1)
    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    diagnostics.addHandler(handler)
    api = gateway(ask, os.environ["API_KEY"], float(os.getenv("TIMEOUT", "60")),
                  int(os.getenv("QUEUE_SIZE", "4")), ask.__self__.warm)
    uvicorn.run(api, host=os.getenv("BIND_HOST", "127.0.0.1"), port=6767, access_log=False)

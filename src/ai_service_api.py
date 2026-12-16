"""Same-origin local management endpoints. No upstream error bodies are public."""
import json
from pathlib import Path
from urllib.parse import urlsplit
from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool
from src.ai_services import AiServiceStore, ServiceError

router = APIRouter(prefix="/api/ai/services")


def _guard(request):
    if request.url.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise HTTPException(403, detail={"code": "forbidden"})
    origin = request.headers.get("origin")
    if origin:
        try:
            parsed = urlsplit(origin)
            valid = (parsed.scheme == request.url.scheme and parsed.hostname == request.url.hostname
                     and (parsed.port or (443 if parsed.scheme == "https" else 80)) == (request.url.port or (443 if request.url.scheme == "https" else 80))
                     and not parsed.username and not parsed.password and not parsed.path and not parsed.query and not parsed.fragment)
        except ValueError:
            valid = False
        if not valid:
            raise HTTPException(403, detail={"code": "forbidden"})
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, detail={"code": "forbidden"})


async def _body(request):
    _guard(request)
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, detail={"code": "invalid_request"})
    content = bytearray()
    async for chunk in request.stream():
        content.extend(chunk)
        if len(content) > 16384:
            raise HTTPException(413, detail={"code": "invalid_request"})
    try:
        value = json.loads(content)
        if not isinstance(value, dict):
            raise ValueError()
        return value
    except (ValueError, UnicodeError):
        raise HTTPException(400, detail={"code": "invalid_request"}) from None


async def _call(method, *args):
    try:
        return await run_in_threadpool(getattr(AiServiceStore(Path.cwd()), method), *args)
    except ServiceError as error:
        raise HTTPException(400, detail={"code": error.code}) from None
    except Exception:
        raise HTTPException(500, detail={"code": "operation_failed"}) from None


@router.get("")
async def public(request: Request):
    _guard(request)
    return await _call("public")


@router.get("/balance")
async def balance(request: Request, force: bool = False):
    _guard(request)
    return await _call("balance", force)


@router.post("")
async def save(request: Request):
    return await _call("save", await _body(request))


@router.post("/activate")
async def activate(request: Request):
    body = await _body(request)
    if "id" not in body:
        raise HTTPException(400, detail={"code": "invalid_request"})
    return await _call("activate", body["id"])


@router.post("/test")
async def test(request: Request):
    return await _call("test", await _body(request))


@router.delete("/{identity}")
async def delete(identity: str, request: Request):
    await _body(request)
    return await _call("delete", identity)

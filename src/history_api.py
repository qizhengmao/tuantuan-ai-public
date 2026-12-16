"""Same-origin operations for the local, account-scoped history library."""
import math
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, UploadFile
from starlette.concurrency import run_in_threadpool

from src.ai_service_api import _body, _guard
from src.chat_library import ForeignAccount


def create_router(resolve):
    router = APIRouter(prefix="/api/history")

    def selected(scope):
        if not isinstance(scope, str) or not scope:
            raise HTTPException(400, detail="请先刷新历史库")
        sync = resolve()
        lib = sync.library(scope) if sync else None
        if not lib:
            raise HTTPException(409, detail="历史来源已变化，请刷新后重试")
        return sync, lib

    def finite(number):
        return type(number) in {int, float} and 0 <= number <= 253402300799 and math.isfinite(number)

    @router.get("/status")
    def status(request: Request):
        _guard(request)
        sync = resolve()
        return sync.status() if sync else {"enabled": False, "stage": "disabled"}

    @router.post("/sync")
    async def sync_now(request: Request):
        data = await _body(request)
        sync = resolve()
        if not sync:
            raise HTTPException(409, detail="历史同步已关闭")
        if data.get("scope"):
            selected(data["scope"])
        sync.request()
        return {"accepted": True}

    @router.post("/import")
    async def upload(request: Request, file: UploadFile):
        _guard(request)
        scope = request.headers.get("x-history-scope")
        sync, lib = selected(scope)
        try:
            suffix = Path(file.filename or "").suffix.lower()
            await run_in_threadpool(sync.import_file, scope, suffix, file.file)
        except ForeignAccount:
            raise HTTPException(409, detail="来源发生变化，文件未合并") from None
        except ValueError as error:
            raise HTTPException(400, detail=str(error)) from None
        except OSError:
            raise HTTPException(507, detail="无法写入历史库，请检查磁盘空间与权限") from None
        return {"accepted": True, "scope": lib.scope}

    async def read(data, method, **kwargs):
        sync, lib = selected(data.get("scope"))
        try:
            result = await run_in_threadpool(getattr(lib, method), **kwargs)
        except (ValueError, OverflowError, UnicodeError):
            raise HTTPException(400, detail="找不到这条消息或条件不正确") from None
        if sync.library(lib.scope) is not lib:
            raise HTTPException(409, detail="历史来源已变化，请刷新后重试")
        return result

    @router.post("/rooms")
    async def rooms(request: Request):
        return {"rooms": await read(await _body(request), "conversations")}

    @router.post("/search")
    async def search(request: Request):
        data = await _body(request)
        query, room = data.get("query", ""), data.get("room", "")
        start, end = data.get("start"), data.get("end")
        before, limit = data.get("before"), data.get("limit", 40)
        if (not isinstance(query, str) or not isinstance(room, str) or len(room)>512 or "\0" in room
                or type(limit) is not int or not 1 <= limit <= 80
                or any(n is not None and not finite(n) for n in (start, end))
                or (start is not None and end is not None and start >= end)
                or before is not None and (not isinstance(before, list) or len(before)!=2
                    or not finite(before[0]) or type(before[1]) is not int or not 0 < before[1] < 2**63)):
            raise HTTPException(400, detail="请检查会话、日期和分页条件")
        return await read(data, "query", query=query, room=room, start=start, end=end, before=before, limit=limit)

    @router.post("/around")
    async def around(request: Request):
        data = await _body(request)
        seq = data.get("seq")
        if type(seq) is not int or not 0 < seq < 2**63:
            raise HTTPException(400, detail="请选择历史消息")
        return {"rows": await read(data, "around", seq=seq)}

    return router

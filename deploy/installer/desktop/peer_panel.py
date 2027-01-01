"""Local-only consent actions. No browser origin, network path or ticket in the DTO."""

import asyncio
import json

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from .peer_center import Outbox
from .peer_device import Inbox
from .preferences import unique


def mount(panel, state, imports):
    state.outbox = Outbox(state, imports)
    state.inbox = Inbox(state)

    @panel.post("/_desktop/peer/{action}")
    async def direct(action: str, request: Request):
        if (
            not state.lan
            or not state.desktop.authorized(request)
            or request.headers.getlist("x-scc-setup") != ["desktop-v1"]
            or request.headers.getlist("content-type") != ["application/json"]
            or request.url.query
        ):
            raise HTTPException(403)
        raw = bytearray()
        async for part in request.stream():
            if len(raw) + len(part) > 4096:
                raise HTTPException(413)
            raw.extend(part)
        try:
            fields = json.loads(raw, object_pairs_hook=unique)
            if not isinstance(fields, dict):
                raise ValueError
            if state.stage == "paired" and state.device:
                result = await asyncio.to_thread(
                    state.inbox.act, state.device, action, fields, request
                )
            elif state.stage == "ready" and state.role == "center":
                result = await asyncio.to_thread(state.outbox.act, request, action, fields)
            else:
                raise ValueError
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(409, "transfer_unavailable") from None
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

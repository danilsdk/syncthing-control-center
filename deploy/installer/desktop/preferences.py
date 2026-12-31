"""Small per-account appearance files, authenticated by the mounted API."""

import json
import re
from typing import Annotated, Literal
from uuid import UUID

from app.api.auth import require_user
from app.contracts.errors import AppError
from app.registry.security import COOKIE_NAME
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError, field_validator

LIMIT = 128 * 1024


class Appearance(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: Annotated[str, Field(min_length=1, max_length=256)] | None = None
    symbol: Annotated[str, Field(max_length=32)] | None = None
    glyph: (
        Literal["folder", "docs", "archive", "photo", "music", "code", "briefcase", "book"] | None
    ) = None

    @field_validator("label", "symbol")
    @classmethod
    def printable(cls, value):
        if value is not None and any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise ValueError("Invalid text")
        return value


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid")
    theme: Literal["system", "dark", "light"] = "system"
    featured: UUID | None = None
    folders: dict[UUID, Appearance] = Field(default_factory=dict, max_length=512)
    hintDismissed: StrictBool = False


def unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Duplicate preference key")
    return result


def normalized(raw):
    if len(raw) > LIMIT:
        raise ValueError("Appearance settings too large")
    obj = json.loads(raw, object_pairs_hook=unique)
    value = Preferences.model_validate(obj).model_dump(mode="json", exclude_none=True)
    data = json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(data) > LIMIT:
        raise ValueError("Appearance settings too large")
    return data


def filename(state, user):
    profile = state.desktop.record["profile"]
    if re.fullmatch("[a-f0-9]{32}", profile) is None:
        raise ValueError("Invalid profile")
    return state.home / f"appearance-{profile}-{UUID(str(user.id)).hex}.json"


def exchange(state, request, raw):
    from desktop.channel import verify

    if state.stage != "ready" or state.role != "center" or not state.api:
        raise HTTPException(409)
    api = state.api
    local = Request(dict(request.scope, app=api))
    try:
        user = require_user(local, local.cookies.get(COOKIE_NAME))
    except AppError as error:
        raise HTTPException(error.status_code) from None
    if state.stage != "ready" or state.api is not api:
        raise HTTPException(409)
    if not state.desktop.authorized(request):
        raise HTTPException(403)
    try:
        path = filename(state, user)
        try:
            if verify(path).st_size > LIMIT:
                raise ValueError
        except FileNotFoundError:
            if raw is None:
                return normalized(b"{}")
        if raw is None:
            return normalized(path.read_bytes())
        state.write(path, raw)
        return raw
    except (OSError, ValueError, RecursionError):
        raise HTTPException(503, "preferences_unavailable") from None


def mount(panel, state, lock):
    import asyncio

    @panel.api_route("/_desktop/preferences", methods=["GET", "PUT"])
    async def preferences(request: Request):
        raw = None
        if request.method == "PUT":
            if request.headers.get("content-type", "").split(";")[0] != "application/json":
                raise HTTPException(415)
            data = bytearray()
            async for chunk in request.stream():
                if len(data) + len(chunk) > LIMIT:
                    raise HTTPException(413)
                data.extend(chunk)
            try:
                raw = normalized(data)
            except (ValueError, ValidationError, RecursionError):
                raise HTTPException(422, "invalid_preferences") from None
        async with lock:
            result = await asyncio.to_thread(exchange, state, request, raw)
        return JSONResponse(json.loads(result), headers={"Cache-Control": "no-store"})

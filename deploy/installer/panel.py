"""Local setup surface, separate from the public application API."""

import asyncio
import hmac
import webbrowser

import uvicorn
from app.registry.admin import create_administrator
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response
from local_stack import LOOPBACK, ROOT, autostart, set_autostart
from pydantic import BaseModel, ConfigDict, SecretStr

PROGRESS = {
    "choose": 0,
    "starting": 5,
    "source": 8,
    "connecting": 10,
    "database": 15,
    "migrations": 45,
    "registering": 60,
    "worker": 70,
    "api": 80,
    "owner": 90,
    "ready": 100,
    "agent": 30,
    "invitation": 40,
    "device": 100,
}
ASSETS = {
    "": "setup.html",
    "setup.js": "setup.js",
    "setup.css": "setup.css",
    "inter-latin.woff2": "inter-latin.woff2",
    "inter-cyrillic.woff2": "inter-cyrillic.woff2",
}


class Owner(BaseModel):
    model_config = ConfigDict(extra="forbid")
    login: str
    password: SecretStr


def create_panel(state, stop):
    panel = FastAPI(lifespan=state.lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    owner_lock = asyncio.Lock()

    @panel.middleware("http")
    async def guard(request: Request, call_next):
        if request.headers.getlist("host") != [state.origin.removeprefix("http://")]:
            return Response(status_code=403)
        if not request.client or request.client.host != LOOPBACK:
            return Response(status_code=403)
        path = request.url.path
        if not path.startswith("/setup/"):
            return await call_next(request)
        if request.method != "GET" or path[7:] not in ASSETS:
            keys = request.headers.getlist("x-scc-setup")
            if len(keys) != 1 or not hmac.compare_digest(keys[0].encode(), state.token.encode()):
                return Response(status_code=403)
            if request.method != "GET" and request.headers.getlist("origin") != [state.origin]:
                return Response(status_code=403)
        result = await call_next(request)
        result.headers["Cache-Control"] = "no-store"
        result.headers["Referrer-Policy"] = "no-referrer"
        result.headers["Content-Security-Policy"] = (
            "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
        )
        return result

    @panel.get("/setup/")
    async def page():
        return FileResponse(ROOT / ASSETS[""])

    @panel.get("/setup/state")
    async def status():
        state.observe()
        stage = state.stage
        actions = {
            "choose": ["center", "device"],
            "owner": ["owner"],
            "ready": ["open"],
            "failed": ["retry"],
            "invitation": ["retry", "back"],
        }.get(stage, [])
        startup = None
        if not state.isolated:
            file, payload = autostart()
            startup = file.is_file() and file.read_bytes() == payload
        source = getattr(state, "source", None)
        if source and stage in {"ready", "owner"}:
            await asyncio.to_thread(source.observe)
            if stage == "ready" and (source.problem or source.can_connect()):
                actions.append("reconnect")
        return dict(
            syncthing=source.status(stage) if source else None,
            role=state.role,
            stage=stage,
            progress=PROGRESS.get(stage, 0),
            failure=state.failure,
            actions=[*actions, "stop"],
            startup=startup,
        )

    @panel.post("/setup/source/{choice}")
    async def select_source(choice: str):
        if state.stage != "source" or choice not in state.source.choices():
            raise HTTPException(409)
        state.start("center", choice)
        return Response(status_code=204)

    @panel.post("/setup/owner")
    async def owner(request: Request):
        async with owner_lock:
            if state.stage != "owner":
                raise HTTPException(409)
            try:
                # Validation failures must not echo any submitted credentials.
                user = Owner.model_validate_json(await request.body())
                await asyncio.to_thread(
                    create_administrator, state.db, user.login, user.password.get_secret_value()
                )
            except ValueError:
                raise HTTPException(422, "invalid_owner") from None
            state.stage = "ready"
            return {"stage": "ready"}

    @panel.post("/setup/{action}")
    async def change(action: str):
        if action == "stop":
            stop()
        elif action in {"enable", "disable"} and not state.isolated:
            try:
                set_autostart(action == "enable")
            except OSError:
                raise HTTPException(409, "startup_unavailable") from None
        elif action == "back" and state.stage == "invitation":
            state.role_file.unlink()
            state.role = None
            state.stage = "choose"
        elif action in ("device", "center") and state.stage == "choose":
            state.start(action)
        elif (
            action == "reconnect"
            and state.stage == "ready"
            and (state.source.problem or state.source.can_connect())
        ):
            state.start("center")
        elif action == "retry" and state.stage in {"invitation", "failed"}:
            state.start(state.role)
        else:
            raise HTTPException(409)
        return Response(status_code=204)

    @panel.get("/setup/{asset}")
    async def asset(asset: str):
        if asset not in ASSETS:
            raise HTTPException(404)
        return FileResponse(ROOT / ASSETS[asset])

    async def application(scope, receive, send):
        state.observe()
        if state.stage != "ready":
            await Response(status_code=503)(scope, receive, send)
            return
        await state.api(scope, receive, send)

    panel.mount("/", application)
    return panel


def serve(state, sock, url):
    def stop():
        server.should_exit = True

    class Server(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets)
            if self.started and url:
                await asyncio.to_thread(webbrowser.open, url)

    config = uvicorn.Config(
        create_panel(state, stop),
        access_log=False,
        proxy_headers=False,
        log_level="warning",
        ws="none",
        server_header=False,
    )
    server = Server(config)
    server.run(sockets=[sock])

"""Local setup surface, separate from the public application API."""

import asyncio
import hmac
import webbrowser

import uvicorn
from app.api.auth import require_admin, require_user
from app.contracts.errors import AppError
from app.registry.admin import create_administrator
from app.registry.security import COOKIE_NAME
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from local_stack import LOOPBACK, ROOT, autostart, set_autostart
from pydantic import BaseModel, ConfigDict, SecretStr

PROGRESS = {
    "choose": 0,
    "starting": 5,
    "checkpoint": 6,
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
    link_lock = asyncio.Lock()

    def authorize(request):
        local = Request(dict(request.scope, app=state.api))
        try:
            return require_admin(local, require_user(local, local.cookies.get(COOKIE_NAME)))
        except AppError as exc:
            raise HTTPException(exc.status_code) from None

    @panel.middleware("http")
    async def guard(request: Request, call_next):
        if request.headers.getlist("host") != [state.origin.removeprefix("http://")]:
            return Response(status_code=403)
        if not request.client or request.client.host != LOOPBACK:
            return Response(status_code=403)
        path = request.url.path
        desktop = getattr(state, "desktop", None)
        if desktop is not None:
            decision = desktop.guard(request, state)
            if decision is not None:
                return decision
        if getattr(state, "operation", None) == "removing" and path != "/setup/state":
            if path != "/_desktop/status":
                return Response(status_code=409)
        if getattr(state, "operation", None) in {"recovering", "updating", "transferring"} and path not in {
            "/setup/state", "/_desktop/status", "/health/ready", "/setup/stop", *("/setup/" + a for a in ASSETS)
        }:
            return Response(status_code=409)
        if not path.startswith("/setup/"):
            response = await call_next(request)
            if (getattr(state, "desktop", None) is not None
                    and path in {"/api/auth/login", "/api/auth/logout"}
                    and 200 <= response.status_code < 300):
                imports.invalidate()
                await asyncio.to_thread(state.outbox.invalidate)
            if path in {"/api/auth/login", "/api/auth/me"} and response.status_code == 200:
                response.headers["X-SCC-Local-Center"] = "1"
                if desktop is not None:
                    response.headers["X-SCC-Desktop"] = "1"
            return response
        if request.method != "GET" or path[7:] not in ASSETS:
            keys = request.headers.getlist("x-scc-setup")
            if len(keys) != 1 or not hmac.compare_digest(keys[0].encode(), state.token.encode()):
                return Response(status_code=403)
            if request.method != "GET" and request.headers.getlist("origin") != [state.origin]:
                return Response(status_code=403)
            token = request.cookies.get(COOKIE_NAME)
            if token and state.stage == "ready":
                try:
                    current = await asyncio.to_thread(state.api.state.auth.authenticate, token)
                except AppError as error:
                    # Setup uses its own key even before login and after a restart.
                    if error.status_code != 401:
                        return Response(status_code=error.status_code)
                else:
                    if current.user.role == "operator":
                        return Response(status_code=403, headers={"X-SCC-Observer": "1"})
        result = await call_next(request)
        result.headers["Cache-Control"] = "no-store"
        result.headers["Referrer-Policy"] = "no-referrer"
        result.headers["Content-Security-Policy"] = (
            "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
        )
        if path == "/setup/" and getattr(state, "desktop", None) is None:
            result.headers["Content-Security-Policy"] += "; connect-src 'self' http://127.0.0.1:*/result"
        return result

    @panel.get("/setup/")
    async def page():
        if getattr(state, "desktop", None) is not None:
            html = (ROOT / ASSETS[""]).read_text(encoding="utf-8")
            return HTMLResponse(html.replace("<head>", '<head><meta name="scc-desktop" content="1">', 1))
        return FileResponse(ROOT / ASSETS[""])

    @panel.get("/setup/state")
    async def status():
        state.observe()
        operation = getattr(state, "operation", None)
        stage = operation if operation in {"recovering", "updating", "transferring"} else state.stage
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
        if getattr(state, "desktop", None) is None or desktop_status(state)["operation"] is None:
            actions.append("stop")
        return dict(
            syncthing=source.status(stage) if source else None,
            lan=getattr(state, "lan", False),
            link=state.device.status if stage in ("paired", "verify") else None,
            device_summary=state.device.summary() if stage == "paired"
            and getattr(state, "desktop", None) is not None else None,
            proof=state.device.proof if stage in ("verify", "paired") else None,
            link_error=getattr(state, "link_error", None),
            role=state.role,
            removal_pending=getattr(state, "removal_pending", False),
            stage=stage,
            progress=PROGRESS.get(stage, 0),
            failure=state.failure,
            operation=operation,
            recovery=stage in {"ready", "failed"} and hasattr(state, "maintenance")
            and operation not in {"send_failed", "receive_failed"}
            and operation != "interrupted",
            actions=actions,
            startup=startup,
        )

    async def maintenance_access(request):
        state.observe()
        if state.stage != "ready" or state.role != "center":
            raise HTTPException(409)
        api = state.api
        await asyncio.to_thread(authorize, request)
        if state.stage != "ready" or state.api is not api:
            raise HTTPException(409)
        return state.maintenance

    if getattr(state, "desktop", None) is not None:
        from desktop.imports import mount as mount_imports
        from desktop.peer_panel import mount as mount_peer
        from desktop.preferences import mount

        from desktop.wizard import Picker, status as desktop_status

        picker = Picker()
        mount(panel, state, link_lock)
        imports = mount_imports(panel, state, authorize, link_lock)
        mount_peer(panel, state, imports)

        @panel.get("/_desktop/status")
        async def background(response: Response):
            response.headers["Cache-Control"] = "no-store"
            return desktop_status(state)

    @panel.get("/setup/maintenance")
    async def maintenance_status(request: Request):
        service = await maintenance_access(request)
        try:
            await asyncio.to_thread(state.db.check_ready)
            status = await asyncio.to_thread(service.status)
        except Exception:
            raise HTTPException(503) from None
        state.observe()
        if state.stage != "ready" or state.maintenance is not service:
            raise HTTPException(409)
        return dict(status, database_ready=True, worker_alive=True, alerts_alive=True)

    @panel.post("/setup/maintenance/backup")
    async def schedule_backup(request: Request):
        service = await maintenance_access(request)
        try:
            # One atomic flag under the same event loop as start/reconnect.
            service.request()
        except OSError:
            raise HTTPException(503) from None
        return Response(status_code=202)

    @panel.post("/setup/update/{action}")
    async def offline_update(request: Request, action: str):
        from recovery import NoSpace
        from update import prepare, receive_package

        async with link_lock:
            service = await maintenance_access(request)
            try:
                if action not in {"check", "apply"}:
                    raise ValueError
                builds = request.headers.getlist("x-scc-build")
                if len(builds) != (1 if action == "apply" else 0):
                    raise ValueError
                result = await receive_package(request, state.home, ROOT, builds[0] if builds else None)
            except NoSpace:
                raise HTTPException(507) from None
            except Exception:
                raise HTTPException(400) from None
            if service is not await maintenance_access(request):
                raise HTTPException(409)
            desktop = getattr(state, "desktop", None)
            if desktop is not None and not desktop.authorized(request):
                raise HTTPException(403)
            if action == "check":
                return result
            if state.task and not state.task.done():
                raise HTTPException(409)

            async def install():
                await asyncio.to_thread(prepare, state, result)
                stop()

            state.operation = "updating"
            state.stage = "updating"
            state.task = asyncio.create_task(install())
            return Response(status_code=202)

    async def recovery_access(request):
        if getattr(state, "operation", None) in {"send_failed", "receive_failed"}:
            raise HTTPException(409)
        if state.stage == "ready":
            return await maintenance_access(request)
        if state.stage != "failed" or state.role != "center" or not hasattr(state, "maintenance"):
            raise HTTPException(409)
        return state.maintenance

    @panel.get("/setup/recovery/list")
    async def recovery_choices(request: Request):
        from recovery import choices

        service = await recovery_access(request)
        return await asyncio.to_thread(choices, service)

    @panel.post("/setup/recovery/apply")
    async def recovery_apply(request: Request):
        async with link_lock:
            service = await recovery_access(request)
            try:
                payload = await request.json()
                kind, sha, password = (payload[k] for k in ("kind", "sha256", "password"))
                if not isinstance(password, str) or not 1 <= len(password) <= 1024:
                    raise ValueError
                if payload["confirm"] is not True or service.state["copies"][kind]["sha256"] != sha:
                    raise ValueError
            except (TypeError, ValueError, KeyError):
                raise HTTPException(400) from None
            if (state.task and not state.task.done()) or state.operation == "interrupted":
                raise HTTPException(409)
            if state.maintenance is not service or state.stage not in {"ready", "failed"}:
                raise HTTPException(409)
            state.restore((kind, sha, password))
            return Response(status_code=202)

    @panel.post("/setup/transfer/{action}")
    async def transfer_action(request: Request, action: str):
        from transfer import LIMIT, begin, decode_key, export_center, import_center, receive_code

        async with link_lock:
            if not state.lan or (state.task and not state.task.done()):
                raise HTTPException(409)
            try:
                if action == "code" and state.stage == "choose":
                    return dict(code=receive_code(state))
                if action == "send" and state.stage == "ready":
                    service = await maintenance_access(request)
                    payload = await request.json()
                    if payload["retire"] is not True or service is not state.maintenance:
                        raise ValueError
                    key = decode_key(payload["code"])
                    if state.stage != "ready":
                        raise HTTPException(409)
                    begin(state, export_center, key)
                    return Response(status_code=202)
                if action == "download" and state.stage == "retired":
                    from maintenance import check

                    path = state.home / "outgoing.sccmove"
                    check(path)
                    return FileResponse(path, filename="SCC.sccmove",
                                        media_type="application/octet-stream")
                if action == "receive" and state.stage == "choose":
                    size = int(request.headers["content-length"])
                    if not 28 < size <= LIMIT or request.headers.get("x-scc-receive") != "confirm":
                        raise ValueError
                    data = await request.body()
                    if state.stage != "choose" or len(data) != size:
                        raise HTTPException(409)
                    begin(state, import_center, data)
                    return Response(status_code=202)
            except (ValueError, KeyError, TypeError, AttributeError, OSError):
                raise HTTPException(400) from None
            raise HTTPException(409)

    @panel.post("/setup/source/{choice}")
    async def select_source(choice: str):
        if state.stage != "source" or choice not in state.source.choices():
            raise HTTPException(409)
        state.start(state.role, choice)
        return Response(status_code=204)

    @panel.get("/setup/lan/status")
    async def invitation(request: Request):
        if state.stage != "ready" or not state.hub:
            raise HTTPException(409)
        hub = state.hub
        await asyncio.to_thread(authorize, request)
        try:
            return await asyncio.to_thread(hub.view)
        except OSError:
            raise HTTPException(503) from None

    @panel.post("/setup/lan/{action}")
    async def pairing(request: Request, action: str):
        from lan_transport import decode, discover

        if not state.lan:
            raise HTTPException(409)
        async with link_lock:
            try:
                fields = await request.json()
                if not isinstance(fields, dict):
                    raise ValueError
                if state.stage == "ready" and state.hub:
                    hub = state.hub
                    await asyncio.to_thread(authorize, request)
                    if state.hub is not hub or state.stage != "ready":
                        raise HTTPException(409)
                    await asyncio.to_thread(hub.action, action, fields)
                elif state.stage == "invitation" and action == "find":
                    return {"codes": await asyncio.to_thread(discover, state.isolated)}
                elif state.stage == "invitation" and action == "join":
                    decode(fields["code"], state.isolated)
                    state.target = fields["code"]
                    state.start("device")
                elif state.stage == "verify" and action == "confirm":
                    await asyncio.to_thread(state.device.confirm, fields["proof"])
                    state.stage = "paired"
                elif action == "decline" and state.stage == "verify":
                    state.target = None
                    state.start("device")
                elif (
                    action == "forget"
                    and state.stage == "paired"
                    and state.device.status in {"denied", "duplicate"}
                ):
                    state.device.path.unlink()
                    state.target = None
                    state.start("device")
                else:
                    raise HTTPException(409)
            except HTTPException:
                raise
            except Exception:
                raise HTTPException(409, "pairing_unavailable") from None
        return Response(status_code=204)

    def share(request, action, fields):
        if not isinstance(fields, dict) or not state.lan:
            raise ValueError
        desktop = getattr(state, "desktop", None)
        if state.stage == "paired" and state.device:
            device = state.device
            if desktop is not None and action in {"picker", "choose"}:
                ticket = picker.request(desktop, request, action, fields, device)
                if action == "picker":
                    return ticket
            if action in ("pause-allow", "pause-deny") and set(fields) == {"operation"}:
                device.pauses.decide(action, fields["operation"])
                action = "status"
            if action == "stop-control" and set(fields) == {"operation"}:
                device.controls.stop(fields["operation"])
                action = "status"
            result = device.receiver.action(action, fields, request=request)
            return dict(
                result,
                controls=device.controls.view(device.record["agent_id"]),
                pauses=device.pauses.view(),
                direct=state.inbox.view(device, request) if desktop is not None else None,
            )
        if state.stage != "ready" or not state.hub:
            raise ValueError
        hub = state.hub
        owner = authorize(request).id
        if desktop is not None and (action == "picker" or (action == "start" and "folder" not in fields)):
            ticket = picker.request(desktop, request, action, fields, hub, owner)
            if action == "picker":
                return ticket
        if action in ("pause-request", "pause-status", "pause-stop"):
            return hub.pauses.action(action, fields)

        def authorized():
            return (
                state.hub is hub
                and state.stage == "ready"
                and hub.listener is not None
                and (desktop is None or desktop.authorized(request))
                and authorize(request).id == owner
            )

        if action == "stop-control" and set(fields) == {"operation"}:
            hub.control.stop(fields["operation"])
            action = "status"
        result = hub.sharing.action(action, fields, owner, authorized)
        return dict(
            result,
            controls=hub.control.view(),
            control_agents=sorted(set(hub.control.agent_ids()) | hub.pauses.agents()),
            control_folders=hub.control.copies(),
            self_agent=hub.control.data.get("agent"),
            direct=state.outbox.status(request) if desktop is not None else None,
        )

    @panel.get("/setup/share/status")
    @panel.post("/setup/share/{action}")
    async def sharing(request: Request, action: str = "status"):
        try:
            if request.method == "GET":
                if action != "status":
                    raise ValueError
                fields = {}
            else:
                if action == "status":
                    raise ValueError
                fields = await request.json()
            return await asyncio.to_thread(share, request, action, fields)
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(409, "share_unavailable") from None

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

    @panel.post("/setup/removal/{action}")
    async def uninstall(action: str, request: Request):
        from removal import begin, fingerprint, plan

        async with link_lock:
            if state.task and not state.task.done():
                raise HTTPException(409)
            role, stage = state.role, state.stage
            if role == "center":
                await maintenance_access(request)
            elif role != "device" or stage not in {"paired", "device", "invitation"}:
                raise HTTPException(409)
            try:
                payload = await request.json()
                if payload["role"] != role or action not in {"check", "apply"}:
                    raise ValueError
                job = await asyncio.to_thread(plan, state)
                state.observe()
                if state.stage != stage or state.role != role:
                    raise ValueError
                stamp = fingerprint(job)
                if action == "check":
                    return dict(stamp=stamp, startup=job["enabled"],
                                files=sum(map(len, job["builds"].values())))
                if payload["confirm"] is not True or payload["stamp"] != stamp:
                    raise ValueError
                if role == "center":
                    await maintenance_access(request)
                desktop = getattr(state, "desktop", None)
                if desktop is not None and not desktop.authorized(request):
                    raise HTTPException(403)
                state.stage, state.operation = "removing", "removing"
                reply = await asyncio.to_thread(begin, state, job)
            except HTTPException:
                raise
            except Exception:
                if state.stage == "removing":
                    state.stage, state.operation = stage, None
                raise HTTPException(409, "removal_blocked") from None
            stop()
            return reply

    @panel.post("/setup/{action}")
    async def change(action: str, request: Request):
        async with link_lock:
            if getattr(state, "desktop", None) is not None and action in {
                "enable", "disable", "stop", "reconnect"
            }:
                if desktop_status(state)["operation"] is not None:
                    raise HTTPException(409)
                if state.stage == "ready":
                    await maintenance_access(request)
            return handle_change(action)

    def handle_change(action):
        if action == "stop":
            stop()
        elif action in {"enable", "disable"} and not state.isolated:
            try:
                set_autostart(action == "enable")
            except OSError:
                raise HTTPException(409, "startup_unavailable") from None
        elif action == "back" and state.stage == "invitation":
            state.target = state.link_error = None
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
            state.resume()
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

    state.exit_server = stop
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

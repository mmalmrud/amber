"""aiohttp application: static shell, /api/state, /api/settings, /ws, /cal stub, mock-hw helpers."""
from __future__ import annotations

import json
import logging

from aiohttp import WSMsgType, web

from amber import paths
from amber.backend.controller import Client, CommandError, Controller

log = logging.getLogger("amber.app")
CTRL = web.AppKey("controller", Controller)
ORIGINS = web.AppKey("allowed_origins", tuple)
LOCAL_ORIGINS = ("http://127.0.0.1:8080", "http://localhost:8080")


@web.middleware
async def no_cache(request: web.Request, handler):
    resp = await handler(request)
    resp.headers.setdefault("Cache-Control", "no-cache")
    return resp


async def api_state(request: web.Request) -> web.Response:
    return web.json_response(request.app[CTRL].snapshot())


async def api_settings(request: web.Request) -> web.Response:
    return web.json_response(request.app[CTRL].settings_payload())


async def cal(request: web.Request) -> web.Response:
    # Milestone 5: room-correction upload window. Stub: no window is ever open yet.
    return web.Response(status=404, text="calibration upload window is not open")


async def index(request: web.Request) -> web.StreamResponse:
    f = paths.SHELL_DIR / "index.html"
    if not f.is_file():
        return web.Response(status=404, text="shell/index.html not found")
    return web.FileResponse(f)


async def ws_handler(request: web.Request) -> web.WebSocketResponse:
    ctrl = request.app[CTRL]
    origin = request.headers.get("Origin")
    if origin is not None and origin not in request.app[ORIGINS]:   # a web page on another site must not drive the amp
        log.warning("rejected websocket from origin %r", origin)
        return web.Response(status=403, text="origin not allowed")
    ws = web.WebSocketResponse(heartbeat=20)
    await ws.prepare(request)
    client = Client(ws)
    ctrl.clients.add(client)
    try:
        await ws.send_str(json.dumps({"type": "state", "data": ctrl.snapshot()}))
        await ws.send_str(json.dumps({"type": "settings", "data": ctrl.settings_payload()}))
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            await _handle_message(ctrl, client, msg.data)
    finally:
        ctrl.clients.discard(client)
        if client.grab:
            ctrl.changed()
    return ws


async def _handle_message(ctrl: Controller, client: Client, text: str) -> None:
    try:
        msg = json.loads(text)
        if msg.get("type") != "cmd":
            raise ValueError("expected a cmd message")
        mid, cmd = msg.get("id"), msg["cmd"]
    except (ValueError, KeyError, AttributeError) as e:
        await client.ws.send_str(json.dumps({"type": "reply", "id": None, "ok": False, "error": f"bad message: {e}"}))
        return
    try:
        result = await ctrl.handle_cmd(client, cmd, msg.get("args") or {})
        reply = {"type": "reply", "id": mid, "ok": True, "result": result}
    except CommandError as e:
        reply = {"type": "reply", "id": mid, "ok": False, "error": str(e)}
    except Exception as e:                       # a bug must not kill the socket
        log.exception("command %s failed", cmd)
        reply = {"type": "reply", "id": mid, "ok": False, "error": f"internal error: {e}"}
    await client.ws.send_str(json.dumps(reply))


# --- mock-hardware helpers (only registered with --mock-hw)
async def mock_input(request: web.Request) -> web.Response:
    ctrl = request.app[CTRL]
    name = request.match_info["name"]
    q = request.query
    if name == "encoder":
        await ctrl.on_input("encoder", int(q.get("delta", "1")))
    elif name in ("push", "long"):
        await ctrl.on_input(name, None)
    elif name == "headphones":
        await ctrl.on_input("headphones", q.get("on", "1") in ("1", "true", "on"))
    elif name == "clip":
        ctrl.camilla.clipped += 5
    elif name == "audio":
        ctrl.camilla.rms_db = float(q.get("db", "-30"))
    else:
        return web.Response(status=404, text="unknown mock input")
    return web.json_response(ctrl.snapshot())


def create_app(ctrl: Controller, *, mock: bool = False, allowed_origins: tuple = LOCAL_ORIGINS) -> web.Application:
    app = web.Application(middlewares=[no_cache])
    app[CTRL] = ctrl
    app[ORIGINS] = tuple(allowed_origins)
    app.router.add_get("/", index)
    app.router.add_get("/api/state", api_state)
    app.router.add_get("/api/settings", api_settings)
    app.router.add_get("/ws", ws_handler)
    app.router.add_route("*", "/cal", cal)
    app.router.add_route("*", "/cal/{tail:.*}", cal)
    if mock:
        app.router.add_post("/mock/{name}", mock_input)
    if paths.SHELL_DIR.is_dir():
        app.router.add_static("/", paths.SHELL_DIR, follow_symlinks=False)

    async def on_start(app):
        await ctrl.start()

    async def on_stop(app):
        await ctrl.stop()

    app.on_startup.append(on_start)
    app.on_cleanup.append(on_stop)
    return app
